import AudioToolbox
import AVFoundation
import CoreAudio
import Foundation
import Speech

// Rivo v2.2 — Native macOS Speech, Adaptive VAD, CoreAudio Mic Binding & Long-Form Helper
// Commands:
//   rivo-speech status     [--locale en-US]
//   rivo-speech devices
//   rivo-speech transcribe <wav_path> [--locale en-US] [--on-device-only]
//   rivo-speech record     <wav_path> [--seconds 4.5] [--mic-uid <uid>]
//   rivo-speech listen     [--locale en-US] [--silence 2.0] [--max-seconds 180] [--min-db -42]
//                          [--mic-uid <uid>] [--save-utterance-dir <dir>] [--on-device-only]
//   rivo-speech wake|live  [--locale en-US] [--phrases "..."] [--silence 2.0] [--trigger-silence 4.5]
//                          [--max-seconds 180] [--min-db -42] [--mic-uid <uid>]
//                          [--save-utterance-dir <dir>] [--on-device-only]

func emit(_ obj: [String: Any]) {
    guard let data = try? JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys]),
          let line = String(data: data, encoding: .utf8) else { return }
    FileHandle.standardOutput.write(Data((line + "\n").utf8))
}

func authString(_ status: SFSpeechRecognizerAuthorizationStatus) -> String {
    switch status {
    case .authorized: return "authorized"
    case .denied: return "denied"
    case .restricted: return "restricted"
    case .notDetermined: return "not_determined"
    @unknown default: return "unknown"
    }
}

func micAuthString(_ status: AVAuthorizationStatus) -> String {
    switch status {
    case .authorized: return "authorized"
    case .denied: return "denied"
    case .restricted: return "restricted"
    case .notDetermined: return "not_determined"
    @unknown default: return "unknown"
    }
}

func parseFlag(_ args: [String], _ flag: String, defaultValue: String) -> String {
    guard let idx = args.firstIndex(of: flag), idx + 1 < args.count else {
        return defaultValue
    }
    return args[idx + 1]
}

// MARK: - CoreAudio Input Device Enumeration & Binding (adapted from OpenClaw pattern)

struct CoreAudioInputDevice {
    let id: AudioObjectID
    let uid: String
    let name: String
    let isDefault: Bool
}

func coreAudioUInt32(_ objectID: AudioObjectID, selector: AudioObjectPropertySelector) -> UInt32? {
    var addr = AudioObjectPropertyAddress(
        mSelector: selector,
        mScope: kAudioObjectPropertyScopeGlobal,
        mElement: kAudioObjectPropertyElementMain
    )
    var val: UInt32 = 0
    var size = UInt32(MemoryLayout<UInt32>.size)
    let st = AudioObjectGetPropertyData(objectID, &addr, 0, nil, &size, &val)
    return st == noErr ? val : nil
}

func coreAudioString(_ objectID: AudioObjectID, selector: AudioObjectPropertySelector) -> String? {
    var addr = AudioObjectPropertyAddress(
        mSelector: selector,
        mScope: kAudioObjectPropertyScopeGlobal,
        mElement: kAudioObjectPropertyElementMain
    )
    var cfVal: Unmanaged<CFString>?
    var size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
    let st = AudioObjectGetPropertyData(objectID, &addr, 0, nil, &size, &cfVal)
    guard st == noErr, let cfVal else { return nil }
    return cfVal.takeRetainedValue() as String
}

func deviceHasInputChannels(_ deviceID: AudioObjectID) -> Bool {
    var addr = AudioObjectPropertyAddress(
        mSelector: kAudioDevicePropertyStreamConfiguration,
        mScope: kAudioDevicePropertyScopeInput,
        mElement: kAudioObjectPropertyElementMain
    )
    var size: UInt32 = 0
    guard AudioObjectGetPropertyDataSize(deviceID, &addr, 0, nil, &size) == noErr, size > 0 else {
        return false
    }
    let raw = UnsafeMutableRawPointer.allocate(byteCount: Int(size), alignment: MemoryLayout<AudioBufferList>.alignment)
    defer { raw.deallocate() }
    let listPtr = raw.bindMemory(to: AudioBufferList.self, capacity: 1)
    guard AudioObjectGetPropertyData(deviceID, &addr, 0, nil, &size, listPtr) == noErr else {
        return false
    }
    return UnsafeMutableAudioBufferListPointer(listPtr).contains { $0.mNumberChannels > 0 }
}

func listCoreAudioInputDevices() -> [CoreAudioInputDevice] {
    let sysObj = AudioObjectID(kAudioObjectSystemObject)
    let defaultID = coreAudioUInt32(sysObj, selector: kAudioHardwarePropertyDefaultInputDevice) ?? 0
    var addr = AudioObjectPropertyAddress(
        mSelector: kAudioHardwarePropertyDevices,
        mScope: kAudioObjectPropertyScopeGlobal,
        mElement: kAudioObjectPropertyElementMain
    )
    var size: UInt32 = 0
    guard AudioObjectGetPropertyDataSize(sysObj, &addr, 0, nil, &size) == noErr, size > 0 else {
        return []
    }
    let count = Int(size) / MemoryLayout<AudioObjectID>.size
    var ids = [AudioObjectID](repeating: 0, count: count)
    guard AudioObjectGetPropertyData(sysObj, &addr, 0, nil, &size, &ids) == noErr else {
        return []
    }
    var out: [CoreAudioInputDevice] = []
    for devID in ids {
        let alive = (coreAudioUInt32(devID, selector: kAudioDevicePropertyDeviceIsAlive) ?? 0) != 0
        guard alive, deviceHasInputChannels(devID),
              let uid = coreAudioString(devID, selector: kAudioDevicePropertyDeviceUID),
              let name = coreAudioString(devID, selector: kAudioObjectPropertyName) else { continue }
        out.append(CoreAudioInputDevice(id: devID, uid: uid, name: name, isDefault: devID == defaultID))
    }
    return out.sorted { lhs, rhs in
        if lhs.isDefault != rhs.isDefault { return lhs.isDefault }
        return lhs.name.localizedCaseInsensitiveCompare(rhs.name) == .orderedAscending
    }
}

func bindMicIfRequested(_ micUID: String?, to inputNode: AVAudioInputNode) {
    guard let uid = micUID?.trimmingCharacters(in: .whitespacesAndNewlines), !uid.isEmpty else {
        return
    }
    guard let match = listCoreAudioInputDevices().first(where: { $0.uid == uid }),
          let audioUnit = inputNode.audioUnit else {
        return
    }
    var devID = match.id
    _ = AudioUnitSetProperty(
        audioUnit,
        kAudioOutputUnitProperty_CurrentDevice,
        kAudioUnitScope_Global,
        0,
        &devID,
        UInt32(MemoryLayout<AudioObjectID>.size)
    )
}

// MARK: - Audio DSP & Canonical 16 kHz Mono PCM16 Encoding

func computeBufferRMS(_ buffer: AVAudioPCMBuffer) -> Double {
    guard let channelData = buffer.floatChannelData?[0] else { return 0.0 }
    let frameCount = Int(buffer.frameLength)
    if frameCount == 0 { return 0.0 }
    var sum: Double = 0.0
    for i in 0..<frameCount {
        let sample = Double(channelData[i])
        sum += sample * sample
    }
    return sqrt(sum / Double(frameCount))
}

func rmsToDBFS(_ rms: Double) -> Double {
    if rms <= 1e-6 { return -120.0 }
    return 20.0 * log10(rms)
}

func ensureMonoPCMBuffer(_ buffer: AVAudioPCMBuffer) -> AVAudioPCMBuffer {
    if buffer.format.channelCount == 1 {
        return buffer
    }
    guard let monoFormat = AVAudioFormat(
        commonFormat: .pcmFormatFloat32,
        sampleRate: buffer.format.sampleRate,
        channels: 1,
        interleaved: false
    ),
    let out = AVAudioPCMBuffer(pcmFormat: monoFormat, frameCapacity: buffer.frameLength),
    let srcData = buffer.floatChannelData,
    let dstData = out.floatChannelData?[0] else {
        return buffer
    }
    let frames = Int(buffer.frameLength)
    let channels = Int(buffer.format.channelCount)
    out.frameLength = buffer.frameLength
    let inv = 1.0 / Float(max(1, channels))
    for i in 0..<frames {
        var sum: Float = 0.0
        for ch in 0..<channels {
            sum += srcData[ch][i]
        }
        dstData[i] = sum * inv
    }
    return out
}

func copyPCMBuffer(_ src: AVAudioPCMBuffer) -> AVAudioPCMBuffer? {
    guard let dst = AVAudioPCMBuffer(pcmFormat: src.format, frameCapacity: src.frameLength) else {
        return nil
    }
    dst.frameLength = src.frameLength
    let channels = Int(src.format.channelCount)
    if let sData = src.floatChannelData, let dData = dst.floatChannelData {
        let byteCount = Int(src.frameLength) * MemoryLayout<Float>.size
        for ch in 0..<channels {
            memcpy(dData[ch], sData[ch], byteCount)
        }
        return dst
    }
    return nil
}

func appendResampledPCM16Mono(_ buffer: AVAudioPCMBuffer, into out: inout Data, targetRate: Double = 16000.0) {
    guard let ch0 = buffer.floatChannelData?[0] else { return }
    let srcCount = Int(buffer.frameLength)
    let srcRate = buffer.format.sampleRate
    guard srcCount > 0, srcRate > 0 else { return }
    let dstCount = max(1, Int(round(Double(srcCount) * targetRate / srcRate)))
    let ratio = Double(max(0, srcCount - 1)) / Double(max(1, dstCount - 1))
    var samples = [Int16](repeating: 0, count: dstCount)
    for i in 0..<dstCount {
        let pos = Double(i) * ratio
        let idx = Int(pos)
        let frac = Float(pos - Double(idx))
        let val: Float
        if idx + 1 < srcCount {
            val = ch0[idx] * (1.0 - frac) + ch0[idx + 1] * frac
        } else {
            val = ch0[min(srcCount - 1, idx)]
        }
        let clamped = max(-1.0, min(1.0, val))
        samples[i] = Int16(clamped * 32767.0)
    }
    samples.withUnsafeBufferPointer { ptr in
        out.append(UnsafeBufferPointer(start: ptr.baseAddress, count: ptr.count))
    }
}

func writePCM16WAV(pcmData: Data, sampleRate: UInt32 = 16000, to url: URL) -> Bool {
    guard !pcmData.isEmpty else { return false }
    let dataSize = UInt32(pcmData.count)
    let chunkSize = 36 + dataSize
    let byteRate = sampleRate * 2
    let blockAlign: UInt16 = 2
    let bitsPerSample: UInt16 = 16
    let audioFormat: UInt16 = 1
    let numChannels: UInt16 = 1
    var header = Data()
    header.append(contentsOf: "RIFF".utf8)
    withUnsafeBytes(of: chunkSize.littleEndian) { header.append(contentsOf: $0) }
    header.append(contentsOf: "WAVEfmt ".utf8)
    var subchunk1: UInt32 = 16
    withUnsafeBytes(of: subchunk1.littleEndian) { header.append(contentsOf: $0) }
    withUnsafeBytes(of: audioFormat.littleEndian) { header.append(contentsOf: $0) }
    withUnsafeBytes(of: numChannels.littleEndian) { header.append(contentsOf: $0) }
    withUnsafeBytes(of: sampleRate.littleEndian) { header.append(contentsOf: $0) }
    withUnsafeBytes(of: byteRate.littleEndian) { header.append(contentsOf: $0) }
    withUnsafeBytes(of: blockAlign.littleEndian) { header.append(contentsOf: $0) }
    withUnsafeBytes(of: bitsPerSample.littleEndian) { header.append(contentsOf: $0) }
    header.append(contentsOf: "data".utf8)
    withUnsafeBytes(of: dataSize.littleEndian) { header.append(contentsOf: $0) }
    header.append(pcmData)
    do {
        try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try header.write(to: url, options: .atomic)
        return true
    } catch {
        return false
    }
}

func isIncompleteClause(_ text: String) -> Bool {
    let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
    if trimmed.isEmpty { return false }
    if trimmed.hasSuffix(",") || trimmed.hasSuffix("،") || trimmed.hasSuffix("-") || trimmed.hasSuffix("…") {
        return true
    }
    let trailing: Set<String> = [
        "and", "or", "but", "then", "so", "because", "also", "for", "to", "into",
        "from", "with", "in", "on", "at", "the", "a", "an", "my", "actually",
        "wait", "after", "before", "while", "if",
        "و", "أو", "او", "بعدين", "ثم", "عشان", "يعني", "على", "في", "من", "لل", "كمان"
    ]
    let words = trimmed.lowercased().split { $0.isWhitespace || $0 == "." || $0 == "?" || $0 == "!" }
    guard let last = words.last else { return false }
    return trailing.contains(String(last))
}

func mergeRollingTranscript(_ committed: String, _ current: String) -> String {
    let c = committed.trimmingCharacters(in: .whitespacesAndNewlines)
    let cur = current.trimmingCharacters(in: .whitespacesAndNewlines)
    if c.isEmpty { return cur }
    if cur.isEmpty { return c }
    let leftWords = c.split(separator: " ").map(String.init)
    let rightWords = cur.split(separator: " ").map(String.init)
    let maxK = min(14, leftWords.count, rightWords.count)
    for k in stride(from: maxK, through: 1, by: -1) {
        let lTail = leftWords.suffix(k).map { $0.lowercased().trimmingCharacters(in: .punctuationCharacters) }
        let rHead = rightWords.prefix(k).map { $0.lowercased().trimmingCharacters(in: .punctuationCharacters) }
        if lTail == rHead {
            return (leftWords + rightWords.dropFirst(k)).joined(separator: " ")
        }
    }
    return "\(c) \(cur)"
}

func ensurePermissionsAndRecognizer(locale: Locale, onDeviceOnly: Bool) -> (SFSpeechRecognizer, Bool) {
    let micStatus = AVCaptureDevice.authorizationStatus(for: .audio)
    if micStatus == .denied || micStatus == .restricted {
        emit([
            "type": "error",
            "code": "mic_denied",
            "message": "Microphone access denied. Enable Rivo in System Settings > Privacy & Security > Microphone."
        ])
        exit(1)
    }

    let group = DispatchGroup()
    var micGranted = (micStatus == .authorized)
    if micStatus == .notDetermined {
        group.enter()
        AVCaptureDevice.requestAccess(for: .audio) { granted in
            micGranted = granted
            group.leave()
        }
    }

    var speechGranted = (SFSpeechRecognizer.authorizationStatus() == .authorized)
    if SFSpeechRecognizer.authorizationStatus() == .notDetermined {
        group.enter()
        SFSpeechRecognizer.requestAuthorization { status in
            speechGranted = (status == .authorized)
            group.leave()
        }
    }
    group.wait()

    guard micGranted else {
        emit([
            "type": "error",
            "code": "mic_denied",
            "message": "Microphone permission not granted. Enable Rivo in System Settings > Privacy & Security > Microphone."
        ])
        exit(1)
    }

    guard speechGranted else {
        emit([
            "type": "error",
            "code": "speech_denied",
            "message": "Speech Recognition permission not granted. Enable Rivo in System Settings > Privacy & Security > Speech Recognition."
        ])
        exit(1)
    }

    guard let recognizer = SFSpeechRecognizer(locale: locale), recognizer.isAvailable else {
        emit([
            "type": "error",
            "code": "recognizer_unavailable",
            "message": "Speech recognizer is unavailable for locale '\(locale.identifier)'."
        ])
        exit(1)
    }

    let useOnDevice = recognizer.supportsOnDeviceRecognition
    if onDeviceOnly && !useOnDevice {
        emit([
            "type": "error",
            "code": "not_on_device",
            "message": "On-device speech recognition is not installed for locale '\(locale.identifier)'."
        ])
        exit(1)
    }

    return (recognizer, useOnDevice)
}

// MARK: - Freefall-Derived Hardware Tap Format, Discrete-Mic PCMConverter & Audio Stall Watch
// (Ported from references/freefall-main/app/Sources/FreefallClient/Audio.swift, MIT License)

func preferredTapFormat(for inputNode: AVAudioInputNode) -> AVAudioFormat {
    // Use hardware input format when valid (Freefall #1207 fix): after binding a saved mic,
    // outputFormat(forBus: 0) can still carry the output device's rate (e.g. 44.1 kHz vs 48 kHz)
    // causing installTap to throw a format mismatch crash.
    let hw = inputNode.inputFormat(forBus: 0)
    if hw.sampleRate > 0 && hw.channelCount > 0 {
        return hw
    }
    return inputNode.outputFormat(forBus: 0)
}

final class FreefallPCM16Converter {
    static let targetFormat = AVAudioFormat(
        commonFormat: .pcmFormatInt16,
        sampleRate: 16_000,
        channels: 1,
        interleaved: true
    )!
    private let converter: AVAudioConverter

    init?(from input: AVAudioFormat) {
        guard let c = AVAudioConverter(from: input, to: Self.targetFormat) else { return nil }
        // Discrete microphone layouts have no speaker positions for mono downmix; CoreAudio may
        // output buffers of all zeros unless we explicitly map channel 0 (Freefall Audio.swift fix).
        if input.channelCount > 1,
           input.channelLayout?.layoutTag == (kAudioChannelLayoutTag_DiscreteInOrder | input.channelCount) {
            c.channelMap = [0]
        }
        self.converter = c
    }

    func appendConverted(_ buffer: AVAudioPCMBuffer, into out: inout Data) -> Bool {
        let ratio = Self.targetFormat.sampleRate / max(1.0, buffer.format.sampleRate)
        let capacity = AVAudioFrameCount(Double(buffer.frameLength) * ratio + 32)
        guard let converted = AVAudioPCMBuffer(pcmFormat: Self.targetFormat, frameCapacity: capacity) else {
            return false
        }
        var fed = false
        var err: NSError?
        converter.convert(to: converted, error: &err) { _, status in
            if fed {
                status.pointee = .noDataNow
                return nil
            }
            fed = true
            status.pointee = .haveData
            return buffer
        }
        guard err == nil, converted.frameLength > 0, let ptr = converted.int16ChannelData?[0] else {
            return false
        }
        out.append(UnsafeBufferPointer(start: ptr, count: Int(converted.frameLength)))
        return true
    }
}

struct MicrophoneAudioWatch {
    let timeoutSeconds: TimeInterval
    private var startedAt: Date? = nil
    private var lastPCM: Date? = nil
    private var warned = false

    init(timeoutSeconds: TimeInterval = 2.5) {
        self.timeoutSeconds = timeoutSeconds
    }

    mutating func start(now: Date = Date()) {
        startedAt = now
        lastPCM = nil
        warned = false
    }

    mutating func stop() {
        startedAt = nil
        lastPCM = nil
        warned = false
    }

    mutating func notePCM(now: Date = Date()) -> Bool {
        guard startedAt != nil else { return false }
        lastPCM = now
        let recovered = warned
        warned = false
        return recovered
    }

    mutating func checkStall(now: Date = Date()) -> Bool {
        guard let start = startedAt, !warned else { return false }
        let ref = lastPCM ?? start
        guard now.timeIntervalSince(ref) >= timeoutSeconds else { return false }
        warned = true
        return true
    }
}

func validateHardwareInput(_ inputNode: AVAudioInputNode) {
    let fmt = preferredTapFormat(for: inputNode)
    guard fmt.sampleRate > 0 && fmt.channelCount > 0 else {
        emit([
            "type": "error",
            "code": "invalid_audio_format",
            "message": "Microphone reported an invalid audio format (0 Hz). Check macOS Sound Input."
        ])
        exit(1)
    }
}

// MARK: - Single-Utterance Adaptive Listener (`listen` — PTT / Hands-Free Long-Form)

final class SpeechController {
    private let locale: Locale
    private let silenceSeconds: Double
    private let maxSeconds: Double
    private let minSpeechDB: Double
    private let speechMarginDB: Double
    private let micUID: String?
    private let saveDir: String?
    private let onDeviceOnly: Bool

    private let audioEngine = AVAudioEngine()
    private var recognizer: SFSpeechRecognizer!
    private var useOnDevice = false
    private var recognitionRequest: SFSpeechAudioBufferRecognitionRequest?
    private var recognitionTask: SFSpeechRecognitionTask?
    private var recognitionGen = 0
    private let lock = NSLock()

    private var committedTranscript = ""
    private var currentTranscript = ""
    private var hasSpeech = false
    private var noiseFloorDB: Double = -58.0
    private var peakDB: Double = -120.0
    private var lastSpeechTime = Date()
    private var sessionRotatedAt = Date()
    private var lastLevelEmit = Date.distantPast
    private var finishing = false
    private var finished = false
    private var pcm16Accumulator = Data()
    private var pcmConverter: FreefallPCM16Converter? = nil
    private var rollingOverlapBuffers: [AVAudioPCMBuffer] = []
    private var timer: DispatchSourceTimer?

    init(
        locale: Locale,
        silenceSeconds: Double,
        maxSeconds: Double,
        minSpeechDB: Double,
        micUID: String?,
        saveDir: String?,
        onDeviceOnly: Bool
    ) {
        self.locale = locale
        self.silenceSeconds = silenceSeconds
        self.maxSeconds = max(15.0, maxSeconds)
        self.minSpeechDB = minSpeechDB
        self.speechMarginDB = 10.0
        self.micUID = micUID
        self.saveDir = saveDir
        self.onDeviceOnly = onDeviceOnly
    }

    private func startRecognitionSession(replay: [AVAudioPCMBuffer]) {
        let req = SFSpeechAudioBufferRecognitionRequest()
        req.shouldReportPartialResults = true
        req.requiresOnDeviceRecognition = useOnDevice
        req.contextualStrings = [
            "Rivo", "Hey Rivo", "Chrome", "Safari", "VS Code", "Discord",
            "Downloads", "Documents", "folders", "handoff", "ريفو", "يا ريفو"
        ]
        recognitionGen += 1
        let gen = recognitionGen
        recognitionRequest = req
        sessionRotatedAt = Date()
        for buf in replay {
            req.append(buf)
        }
        recognitionTask = recognizer.recognitionTask(with: req) { [weak self] result, error in
            guard let self else { return }
            self.lock.lock()
            if gen != self.recognitionGen || self.finished {
                self.lock.unlock()
                return
            }
            if let result {
                let text = result.bestTranscription.formattedString.trimmingCharacters(in: .whitespacesAndNewlines)
                if !text.isEmpty {
                    self.currentTranscript = text
                    self.hasSpeech = true
                    self.lastSpeechTime = Date()
                }
                let combined = mergeRollingTranscript(self.committedTranscript, self.currentTranscript)
                let isFinal = result.isFinal
                let isFinishing = self.finishing
                self.lock.unlock()
                if !combined.isEmpty {
                    if isFinal && isFinishing {
                        self.complete(with: combined)
                    } else {
                        emit(["type": "partial", "text": combined])
                    }
                }
            } else if let error {
                let combined = mergeRollingTranscript(self.committedTranscript, self.currentTranscript)
                let isFinishing = self.finishing
                self.lock.unlock()
                let msgLower = error.localizedDescription.lowercased()
                if isFinishing || !combined.isEmpty {
                    if isFinishing {
                        self.complete(with: combined)
                    }
                } else if msgLower.contains("no speech detected") || msgLower.contains("canceled") || msgLower.contains("cancelled") {
                    self.complete(with: "")
                } else {
                    emit(["type": "error", "code": "recognition_error", "message": error.localizedDescription])
                    self.cleanupAndExit(code: 1)
                }
            } else {
                self.lock.unlock()
            }
        }
    }

    func run() {
        let (rec, onDev) = ensurePermissionsAndRecognizer(locale: locale, onDeviceOnly: onDeviceOnly)
        self.recognizer = rec
        self.useOnDevice = onDev

        let inputNode = audioEngine.inputNode
        bindMicIfRequested(micUID, to: inputNode)
        validateHardwareInput(inputNode)

        lock.lock()
        startRecognitionSession(replay: [])
        lock.unlock()

        let tapFmt = preferredTapFormat(for: inputNode)
        self.pcmConverter = FreefallPCM16Converter(from: tapFmt)
        inputNode.installTap(onBus: 0, bufferSize: 1024, format: tapFmt) { [weak self] buffer, _ in
            guard let self else { return }
            let mono = ensureMonoPCMBuffer(buffer)
            let rms = computeBufferRMS(mono)
            let db = rmsToDBFS(rms)
            let now = Date()

            self.lock.lock()
            let threshold = max(self.minSpeechDB, self.noiseFloorDB + self.speechMarginDB)
            let voiced = db > threshold
            if !self.hasSpeech && !voiced {
                let alpha = db < self.noiseFloorDB ? 0.08 : 0.02
                self.noiseFloorDB = max(-75.0, min(-25.0, self.noiseFloorDB + (db - self.noiseFloorDB) * alpha))
            }
            if voiced {
                self.hasSpeech = true
                self.lastSpeechTime = now
                self.peakDB = max(self.peakDB, db)
            }
            if let copied = copyPCMBuffer(mono) {
                self.rollingOverlapBuffers.append(copied)
                if self.rollingOverlapBuffers.count > 45 {
                    self.rollingOverlapBuffers.removeFirst(self.rollingOverlapBuffers.count - 45)
                }
            }
            if self.saveDir != nil {
                if self.pcmConverter?.appendConverted(buffer, into: &self.pcm16Accumulator) != true {
                    appendResampledPCM16Mono(mono, into: &self.pcm16Accumulator)
                }
            }
            let req = self.recognitionRequest
            let shouldEmit = now.timeIntervalSince(self.lastLevelEmit) >= 0.075
            if shouldEmit { self.lastLevelEmit = now }
            self.lock.unlock()

            req?.append(mono)
            if shouldEmit {
                let normLevel = min(1.0, max(0.0, (db + 60.0) / 48.0))
                emit(["type": "level", "rms": round(normLevel * 1000.0) / 1000.0, "db": round(db * 10.0) / 10.0])
            }
        }

        audioEngine.prepare()
        do {
            try audioEngine.start()
        } catch {
            inputNode.removeTap(onBus: 0)
            emit(["type": "error", "code": "audio_start_failed", "message": "Could not start mic: \(error.localizedDescription)"])
            exit(1)
        }

        emit(["type": "ready", "locale": locale.identifier, "on_device": useOnDevice])

        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            while let line = readLine(strippingNewline: true) {
                let cmd = line.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
                if cmd == "stop" || cmd == "cancel" {
                    self?.beginFinalize(cancelled: cmd == "cancel")
                    return
                }
            }
            self?.beginFinalize(cancelled: false)
        }

        let startTime = Date()
        let t = DispatchSource.makeTimerSource(queue: DispatchQueue.global(qos: .utility))
        t.schedule(deadline: .now() + 0.15, repeating: 0.15)
        t.setEventHandler { [weak self] in
            guard let self else { return }
            let now = Date()
            self.lock.lock()
            if self.finishing || self.finished {
                self.lock.unlock()
                return
            }
            let spoke = self.hasSpeech
            let idle = now.timeIntervalSince(self.lastSpeechTime)
            let total = now.timeIntervalSince(startTime)
            let rotatedAge = now.timeIntervalSince(self.sessionRotatedAt)
            let combined = mergeRollingTranscript(self.committedTranscript, self.currentTranscript)
            let effectiveSilence = self.silenceSeconds + (isIncompleteClause(combined) ? 1.2 : 0.0)

            // Seamlessly rotate Apple Speech every 48s before its ~60s hard ceiling
            if rotatedAge >= 48.0 && total < self.maxSeconds {
                self.committedTranscript = combined
                self.currentTranscript = ""
                let oldReq = self.recognitionRequest
                let oldTask = self.recognitionTask
                let replay = Array(self.rollingOverlapBuffers.suffix(24))
                self.startRecognitionSession(replay: replay)
                self.lock.unlock()
                oldReq?.endAudio()
                oldTask?.cancel()
                return
            }
            self.lock.unlock()

            if total >= self.maxSeconds {
                self.beginFinalize(cancelled: false)
            } else if self.silenceSeconds > 0 && spoke && idle >= effectiveSilence {
                self.beginFinalize(cancelled: false)
            }
        }
        t.resume()
        self.timer = t
        RunLoop.main.run()
    }

    private func beginFinalize(cancelled: Bool) {
        lock.lock()
        if finishing || finished {
            lock.unlock()
            return
        }
        finishing = true
        let current = mergeRollingTranscript(committedTranscript, currentTranscript)
        lock.unlock()

        audioEngine.stop()
        audioEngine.inputNode.removeTap(onBus: 0)
        recognitionRequest?.endAudio()

        if cancelled {
            recognitionTask?.cancel()
            cleanupAndExit(code: 0)
            return
        }

        DispatchQueue.global(qos: .userInitiated).asyncAfter(deadline: .now() + 0.9) { [weak self] in
            guard let self else { return }
            self.lock.lock()
            let combined = mergeRollingTranscript(self.committedTranscript, self.currentTranscript)
            let text = combined.isEmpty ? current : combined
            let done = self.finished
            self.lock.unlock()
            if !done {
                self.complete(with: text)
            }
        }
    }

    private func complete(with text: String) {
        lock.lock()
        if finished {
            lock.unlock()
            return
        }
        finished = true
        let pcm = pcm16Accumulator
        let outDir = saveDir
        lock.unlock()

        var payload: [String: Any] = ["type": "final", "text": text]
        if let outDir, !pcm.isEmpty {
            let wavURL = URL(fileURLWithPath: outDir).appendingPathComponent("listen_\(UUID().uuidString).wav")
            if writePCM16WAV(pcmData: pcm, to: wavURL) {
                payload["audio_path"] = wavURL.path
            }
        }
        emit(payload)
        cleanupAndExit(code: 0)
    }

    private func cleanupAndExit(code: Int32) {
        timer?.cancel()
        audioEngine.stop()
        recognitionTask?.cancel()
        exit(code)
    }
}

// MARK: - Continuous Adaptive VAD + Rolling Long-Form Wake/Live/Barge-In Listener

final class WakeController {
    private let locale: Locale
    private let phrases: [String]
    private let onDeviceOnly: Bool
    private let micUID: String?
    private let saveDir: String?

    private var recognizer: SFSpeechRecognizer!
    private var useOnDevice = false
    private let audioEngine = AVAudioEngine()
    private var tapInstalled = false
    private let lock = NSLock()

    // Modes: "open" (continuous addressed), "wake" (wake-word gated), "barge_in" (TTS interrupt monitor)
    private var listenMode: String
    private var paused = false
    private var stopping = false

    // Adaptive VAD parameters (configurable from Python!)
    private var minSpeechDB: Double
    private var speechMarginDB: Double = 10.0
    private var silenceEndpointSeconds: Double
    private var clauseExtensionSeconds: Double = 1.2
    private var triggerOnlySilenceSeconds: Double
    private var maxCommandSeconds: Double
    private let idleTeardownSeconds: Double = 4.0
    private let sessionRotateSeconds: Double = 48.0
    private let noiseEscapeMs: Double = 900.0
    private let noiseEscapeDB: Double = 10.0
    private let noiseSteadyDB: Double = 6.0

    // Adaptive noise floor & steady noise escape state
    private var noiseFloorDB: Double = -58.0
    private var peakDB: Double = -120.0
    private var steadyNoiseStart: Date? = nil
    private var steadyLoDB: Double = 0.0
    private var steadyHiDB: Double = 0.0
    private var speechOnsetStart: Date? = nil

    // Pre-roll + active PCM capture buffers
    private var preRoll: [AVAudioPCMBuffer] = []
    private let maxPreRollBuffers = 24  // ~500 ms at 48 kHz / 1024 frames
    private var rollingOverlapBuffers: [AVAudioPCMBuffer] = []
    private var utterancePCM16 = Data()
    private var pcmConverter: FreefallPCM16Converter? = nil
    private var audioWatch = MicrophoneAudioWatch(timeoutSeconds: 3.0)
    private var stallRecoveryCount = 0

    // Active recognition session state
    private var activeRequest: SFSpeechAudioBufferRecognitionRequest?
    private var activeTask: SFSpeechRecognitionTask?
    private var activeSessionId: Int = 0
    private var utteranceStartedAt = Date.distantPast
    private var sessionRotatedAt = Date.distantPast
    private var lastVoiceAt = Date.distantPast
    private var lastLevelEmit = Date.distantPast
    private var committedTranscript = ""
    private var currentTranscript = ""
    private var wakeSpottedAt: Date? = nil
    private var heardBeyondWake = false
    private var cooldownUntil = Date.distantPast
    private var watchdog: DispatchSourceTimer?

    init(
        locale: Locale,
        phrases: [String],
        onDeviceOnly: Bool,
        initialMode: String,
        silenceSeconds: Double,
        triggerOnlySilenceSeconds: Double,
        maxCommandSeconds: Double,
        minSpeechDB: Double,
        micUID: String?,
        saveDir: String?
    ) {
        self.locale = locale
        self.phrases = phrases.map { $0.lowercased().trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty }
        self.onDeviceOnly = onDeviceOnly
        self.listenMode = initialMode
        self.silenceEndpointSeconds = max(0.9, silenceSeconds)
        self.triggerOnlySilenceSeconds = max(2.0, triggerOnlySilenceSeconds)
        self.maxCommandSeconds = max(20.0, maxCommandSeconds)
        self.minSpeechDB = minSpeechDB
        self.micUID = micUID
        self.saveDir = saveDir
    }

    private func containsWakePhrase(_ text: String) -> Bool {
        let lower = text.lowercased()
        for phrase in phrases {
            if lower.contains(phrase) { return true }
        }
        return false
    }

    private func hasTextAfterWake(_ text: String) -> Bool {
        let lower = text.lowercased()
        for phrase in phrases {
            if let range = lower.range(of: phrase) {
                let tail = lower[range.upperBound...].trimmingCharacters(in: CharacterSet.whitespacesAndNewlines.union(.punctuationCharacters))
                if tail.count >= 2 { return true }
            }
        }
        return false
    }

    func run() {
        let (rec, onDev) = ensurePermissionsAndRecognizer(locale: locale, onDeviceOnly: onDeviceOnly)
        self.recognizer = rec
        self.useOnDevice = onDev

        startAudioEngine()
        emit([
            "type": "wake_ready",
            "locale": locale.identifier,
            "on_device": useOnDevice,
            "mode": listenMode
        ])

        // Control commands on stdin: "pause", "resume", "mode open|wake|barge_in", "config ...", "stop"
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            while let line = readLine(strippingNewline: true) {
                let cmd = line.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
                if cmd == "pause" {
                    self?.setPaused(true)
                } else if cmd == "resume" {
                    self?.setPaused(false)
                } else if cmd == "mode open" {
                    self?.setMode("open")
                } else if cmd == "mode wake" {
                    self?.setMode("wake")
                } else if cmd == "mode barge_in" {
                    self?.setMode("barge_in")
                } else if cmd == "stop" || cmd == "quit" {
                    self?.shutdown()
                    return
                }
            }
            self?.shutdown()
        }

        let t = DispatchSource.makeTimerSource(queue: DispatchQueue.global(qos: .utility))
        t.schedule(deadline: .now() + 0.15, repeating: 0.15)
        t.setEventHandler { [weak self] in
            self?.tickWatchdog()
        }
        t.resume()
        self.watchdog = t
        RunLoop.main.run()
    }

    private func startAudioEngine() {
        let inputNode = audioEngine.inputNode
        if tapInstalled {
            inputNode.removeTap(onBus: 0)
            tapInstalled = false
        }
        bindMicIfRequested(micUID, to: inputNode)
        validateHardwareInput(inputNode)
        let tapFmt = preferredTapFormat(for: inputNode)
        self.pcmConverter = FreefallPCM16Converter(from: tapFmt)
        inputNode.installTap(onBus: 0, bufferSize: 1024, format: tapFmt) { [weak self] buffer, _ in
            self?.handleAudioBuffer(buffer)
        }
        tapInstalled = true
        audioEngine.prepare()
        do {
            try audioEngine.start()
            lock.lock()
            audioWatch.start()
            lock.unlock()
        } catch {
            inputNode.removeTap(onBus: 0)
            tapInstalled = false
            emit(["type": "error", "code": "audio_start_failed", "message": "Could not start wake audio engine: \(error.localizedDescription)"])
            exit(1)
        }
    }

    private func setMode(_ newMode: String) {
        lock.lock()
        if listenMode == newMode {
            lock.unlock()
            return
        }
        listenMode = newMode
        let (req, task) = detachSessionLocked()
        lock.unlock()
        req?.endAudio()
        task?.cancel()
        emit(["type": "mode_changed", "mode": newMode])
    }

    private func setPaused(_ shouldPause: Bool) {
        lock.lock()
        if paused == shouldPause {
            lock.unlock()
            return
        }
        paused = shouldPause
        preRoll.removeAll()
        let (req, task) = detachSessionLocked()
        lock.unlock()

        req?.endAudio()
        task?.cancel()

        if shouldPause {
            lock.lock()
            audioWatch.stop()
            lock.unlock()
            audioEngine.stop()
            if tapInstalled {
                audioEngine.inputNode.removeTap(onBus: 0)
                tapInstalled = false
            }
            emit(["type": "wake_paused"])
        } else {
            startAudioEngine()
            emit(["type": "wake_resumed"])
        }
    }

    private func detachSessionLocked() -> (SFSpeechAudioBufferRecognitionRequest?, SFSpeechRecognitionTask?) {
        let req = activeRequest
        let task = activeTask
        activeRequest = nil
        activeTask = nil
        committedTranscript = ""
        currentTranscript = ""
        wakeSpottedAt = nil
        heardBeyondWake = false
        peakDB = -120.0
        steadyNoiseStart = nil
        speechOnsetStart = nil
        rollingOverlapBuffers.removeAll()
        utterancePCM16.removeAll(keepingCapacity: false)
        activeSessionId += 1
        return (req, task)
    }

    private func spinRecognitionLocked(replay: [AVAudioPCMBuffer], currentBuffer: AVAudioPCMBuffer?) -> (SFSpeechAudioBufferRecognitionRequest, Int) {
        let req = SFSpeechAudioBufferRecognitionRequest()
        req.shouldReportPartialResults = true
        req.requiresOnDeviceRecognition = useOnDevice
        req.contextualStrings = [
            "Rivo", "Hey Rivo", "OK Rivo", "ريفو", "يا ريفو",
            "Chrome", "Safari", "VS Code", "Downloads", "Documents", "folders", "stop", "wait", "استنى"
        ] + phrases
        activeRequest = req
        activeSessionId += 1
        let sid = activeSessionId
        sessionRotatedAt = Date()
        for b in replay { req.append(b) }
        if let currentBuffer { req.append(currentBuffer) }
        return (req, sid)
    }

    private func handleAudioBuffer(_ rawBuffer: AVAudioPCMBuffer) {
        let buffer = ensureMonoPCMBuffer(rawBuffer)
        let rms = computeBufferRMS(buffer)
        let db = rmsToDBFS(rms)
        let now = Date()

        lock.lock()
        let recoveredFromStall = audioWatch.notePCM(now: now)
        if recoveredFromStall {
            stallRecoveryCount = 0
        }
        if paused || stopping || now < cooldownUntil {
            lock.unlock()
            if recoveredFromStall { emit(["type": "mic_recovered"]) }
            return
        }
        if recoveredFromStall {
            lock.unlock()
            emit(["type": "mic_recovered"])
            lock.lock()
        }

        // During TTS barge-in mode, elevate margin by +6 dB so speaker playback bleed rarely opens ASR
        let extraMargin = (listenMode == "barge_in") ? 6.0 : 0.0
        let thresholdDB = max(minSpeechDB + extraMargin, noiseFloorDB + speechMarginDB + extraMargin)
        let voiced = db > thresholdDB

        if let req = activeRequest {
            let emitLevel = (listenMode != "barge_in") && now.timeIntervalSince(lastLevelEmit) >= 0.085
            if emitLevel { lastLevelEmit = now }

            if voiced {
                lastVoiceAt = now
                peakDB = max(peakDB, db)
                // Steady noise escape tracking
                if db > peakDB - noiseEscapeDB {
                    steadyNoiseStart = nil
                } else {
                    if let _ = steadyNoiseStart {
                        let lo = min(steadyLoDB, db)
                        let hi = max(steadyHiDB, db)
                        if (hi - lo) <= noiseSteadyDB {
                            steadyLoDB = lo
                            steadyHiDB = hi
                        } else {
                            steadyNoiseStart = now
                            steadyLoDB = db
                            steadyHiDB = db
                        }
                    } else {
                        steadyNoiseStart = now
                        steadyLoDB = db
                        steadyHiDB = db
                    }
                }
            }

            if let copied = copyPCMBuffer(buffer) {
                rollingOverlapBuffers.append(copied)
                if rollingOverlapBuffers.count > 45 {
                    rollingOverlapBuffers.removeFirst(rollingOverlapBuffers.count - 45)
                }
            }
            if saveDir != nil && utterancePCM16.count < Int(maxCommandSeconds) * 32000 {
                if pcmConverter?.appendConverted(rawBuffer, into: &utterancePCM16) != true {
                    appendResampledPCM16Mono(buffer, into: &utterancePCM16)
                }
            }
            lock.unlock()

            req.append(buffer)
            if emitLevel {
                let normLevel = min(1.0, max(0.0, (db + 60.0) / 48.0))
                emit(["type": "level", "rms": round(normLevel * 1000.0) / 1000.0, "db": round(db * 10.0) / 10.0])
            }
            return
        }

        // Idle adaptive noise floor update + rolling pre-roll buffer
        if !voiced {
            let alpha = db < noiseFloorDB ? 0.08 : 0.02
            noiseFloorDB = max(-75.0, min(-25.0, noiseFloorDB + (db - noiseFloorDB) * alpha))
            speechOnsetStart = nil
        }
        if let copied = copyPCMBuffer(buffer) {
            preRoll.append(copied)
            if preRoll.count > maxPreRollBuffers {
                preRoll.removeFirst(preRoll.count - maxPreRollBuffers)
            }
        }
        guard voiced else {
            lock.unlock()
            return
        }

        // Require ~120 ms sustained speech onset so brief keyboard clicks don't spin up ASR
        if speechOnsetStart == nil {
            speechOnsetStart = now
            lock.unlock()
            return
        }
        if now.timeIntervalSince(speechOnsetStart!) < 0.12 {
            lock.unlock()
            return
        }

        // Speech confirmed -> activate on-device recognition with full pre-roll replay!
        utteranceStartedAt = now
        lastVoiceAt = now
        peakDB = db
        steadyNoiseStart = nil
        committedTranscript = ""
        currentTranscript = ""
        wakeSpottedAt = nil
        heardBeyondWake = false
        utterancePCM16.removeAll(keepingCapacity: true)

        let replay = preRoll
        preRoll.removeAll()
        if saveDir != nil {
            for b in replay { appendResampledPCM16Mono(b, into: &utterancePCM16) }
            if pcmConverter?.appendConverted(rawBuffer, into: &utterancePCM16) != true {
                appendResampledPCM16Mono(buffer, into: &utterancePCM16)
            }
        }
        let (req, sid) = spinRecognitionLocked(replay: replay, currentBuffer: buffer)
        lock.unlock()

        emit(["type": "speech_start", "db": round(db * 10.0) / 10.0, "noise_db": round(noiseFloorDB * 10.0) / 10.0])

        let task = recognizer.recognitionTask(with: req) { [weak self] result, error in
            self?.handleRecognitionCallback(sessionId: sid, result: result, error: error)
        }
        lock.lock()
        if activeSessionId == sid {
            activeTask = task
        } else {
            lock.unlock()
            task.cancel()
            return
        }
        lock.unlock()
    }

    private func savePCMIfAvailable(_ pcm: Data, prefix: String) -> String? {
        guard let saveDir, !pcm.isEmpty else { return nil }
        let url = URL(fileURLWithPath: saveDir).appendingPathComponent("\(prefix)_\(UUID().uuidString).wav")
        return writePCM16WAV(pcmData: pcm, to: url) ? url.path : nil
    }

    private func handleRecognitionCallback(sessionId: Int, result: SFSpeechRecognitionResult?, error: Error?) {
        let now = Date()
        var emitKind: String? = nil
        var emitText: String? = nil
        var emitAudioPath: String? = nil
        var emitWakeNotice: String? = nil
        var partialToEmit: String? = nil
        var toCancel: (SFSpeechAudioBufferRecognitionRequest?, SFSpeechRecognitionTask?) = (nil, nil)

        lock.lock()
        guard sessionId == activeSessionId, !paused, !stopping else {
            lock.unlock()
            return
        }
        let mode = listenMode
        if let result {
            let text = result.bestTranscription.formattedString.trimmingCharacters(in: .whitespacesAndNewlines)
            if !text.isEmpty {
                currentTranscript = text
                lastVoiceAt = now
                let combined = mergeRollingTranscript(committedTranscript, currentTranscript)
                if mode == "wake" && wakeSpottedAt == nil && containsWakePhrase(combined) {
                    wakeSpottedAt = now
                    emitWakeNotice = combined
                }
                if wakeSpottedAt != nil && hasTextAfterWake(combined) {
                    heardBeyondWake = true
                }
                if !result.isFinal {
                    if mode == "open" || mode == "barge_in" || wakeSpottedAt != nil {
                        partialToEmit = combined
                    }
                }
            }
            if result.isFinal {
                let combined = mergeRollingTranscript(committedTranscript, currentTranscript)
                let pcmCopy = utterancePCM16
                if mode == "barge_in" && !combined.isEmpty {
                    emitKind = "barge_in"
                    emitText = combined
                    cooldownUntil = now.addingTimeInterval(0.35)
                } else if mode == "open" && !combined.isEmpty {
                    emitKind = "utterance"
                    emitText = combined
                    emitAudioPath = savePCMIfAvailable(pcmCopy, prefix: "utt")
                    cooldownUntil = now.addingTimeInterval(0.45)
                } else if mode == "wake" && (wakeSpottedAt != nil || containsWakePhrase(combined)) && !combined.isEmpty {
                    emitKind = "wake"
                    emitText = combined
                    emitAudioPath = savePCMIfAvailable(pcmCopy, prefix: "wake")
                    cooldownUntil = now.addingTimeInterval(0.6)
                }
                toCancel = detachSessionLocked()
            }
        } else if error != nil {
            let combined = mergeRollingTranscript(committedTranscript, currentTranscript)
            let pcmCopy = utterancePCM16
            if mode == "barge_in" && !combined.isEmpty {
                emitKind = "barge_in"
                emitText = combined
                cooldownUntil = now.addingTimeInterval(0.35)
            } else if mode == "open" && !combined.isEmpty {
                emitKind = "utterance"
                emitText = combined
                emitAudioPath = savePCMIfAvailable(pcmCopy, prefix: "utt")
                cooldownUntil = now.addingTimeInterval(0.45)
            } else if mode == "wake" && wakeSpottedAt != nil && !combined.isEmpty {
                emitKind = "wake"
                emitText = combined
                emitAudioPath = savePCMIfAvailable(pcmCopy, prefix: "wake")
                cooldownUntil = now.addingTimeInterval(0.6)
            }
            toCancel = detachSessionLocked()
        }
        lock.unlock()

        toCancel.0?.endAudio()
        toCancel.1?.cancel()
        if let wakeNotice = emitWakeNotice {
            emit(["type": "wake_detected", "text": wakeNotice])
        }
        if let partial = partialToEmit {
            emit(["type": "partial", "text": partial])
        }
        if let kind = emitKind, let text = emitText, !text.isEmpty {
            var obj: [String: Any] = ["type": kind, "text": text]
            if let path = emitAudioPath { obj["audio_path"] = path }
            emit(obj)
        }
    }

    private func tickWatchdog() {
        let now = Date()
        var emitKind: String? = nil
        var emitText: String? = nil
        var emitAudioPath: String? = nil
        var toCancel: (SFSpeechAudioBufferRecognitionRequest?, SFSpeechRecognitionTask?) = (nil, nil)

        lock.lock()
        if paused || stopping {
            lock.unlock()
            return
        }
        // Freefall MicrophoneAudioWatch: detect silent CoreAudio stalls & recover automatically!
        if audioWatch.checkStall(now: now) {
            stallRecoveryCount += 1
            let count = stallRecoveryCount
            let (oldReq, oldTask) = detachSessionLocked()
            lock.unlock()
            oldReq?.endAudio()
            oldTask?.cancel()
            emit(["type": "mic_stalled", "attempt": count, "message": "Microphone audio stalled — restarting capture"])
            if count <= 3 {
                audioEngine.stop()
                if tapInstalled {
                    audioEngine.inputNode.removeTap(onBus: 0)
                    tapInstalled = false
                }
                startAudioEngine()
            }
            return
        }
        if activeRequest == nil {
            lock.unlock()
            return
        }
        let mode = listenMode
        let idleFor = now.timeIntervalSince(lastVoiceAt)
        let uttAge = now.timeIntervalSince(utteranceStartedAt)
        let rotAge = now.timeIntervalSince(sessionRotatedAt)
        let combined = mergeRollingTranscript(committedTranscript, currentTranscript)

        let escapedNoise = (steadyNoiseStart != nil) && (now.timeIntervalSince(steadyNoiseStart!) * 1000.0 >= noiseEscapeMs)
        if escapedNoise {
            noiseFloorDB = min(-25.0, max(noiseFloorDB, steadyHiDB))
        }

        // Seamless rolling session rotation before Apple Speech's ~60s ceiling (zero truncation on 2-3 min commands!)
        if rotAge >= sessionRotateSeconds && uttAge < maxCommandSeconds && (mode == "open" || wakeSpottedAt != nil) {
            committedTranscript = combined
            currentTranscript = ""
            let oldReq = activeRequest
            let oldTask = activeTask
            let replay = Array(rollingOverlapBuffers.suffix(24))
            let (newReq, sid) = spinRecognitionLocked(replay: replay, currentBuffer: nil)
            lock.unlock()

            oldReq?.endAudio()
            oldTask?.cancel()
            let newTask = recognizer.recognitionTask(with: newReq) { [weak self] res, err in
                self?.handleRecognitionCallback(sessionId: sid, result: res, error: err)
            }
            lock.lock()
            if activeSessionId == sid { activeTask = newTask } else { newTask.cancel() }
            lock.unlock()
            return
        }

        let effectiveSilence = silenceEndpointSeconds + (isIncompleteClause(combined) ? clauseExtensionSeconds : 0.0)

        if mode == "barge_in" {
            // Fast 0.45s finality for spoken barge-in ("Stop!", "Wait!", "استنى")
            if !combined.isEmpty && (idleFor >= 0.45 || uttAge >= 4.0) {
                emitKind = "barge_in"
                emitText = combined
                cooldownUntil = now.addingTimeInterval(0.35)
                toCancel = detachSessionLocked()
            } else if combined.isEmpty && idleFor >= 2.0 {
                toCancel = detachSessionLocked()
            }
        } else if mode == "open" {
            if (!combined.isEmpty || utterancePCM16.count >= 16000) && (idleFor >= effectiveSilence || escapedNoise || uttAge >= maxCommandSeconds) {
                emitKind = "utterance"
                emitText = combined
                emitAudioPath = savePCMIfAvailable(utterancePCM16, prefix: "utt")
                cooldownUntil = now.addingTimeInterval(0.45)
                toCancel = detachSessionLocked()
            } else if combined.isEmpty && (idleFor >= idleTeardownSeconds || uttAge >= sessionRotateSeconds) {
                toCancel = detachSessionLocked()
            }
        } else if wakeSpottedAt != nil {
            // Adaptive wake capture: wait up to triggerOnlySilenceSeconds (4.5s) if user paused right after "Rivo",
            // or effectiveSilence (2.0s + 1.2s clause grace) once command started — and NEVER cut at 6s!
            let silenceLimit = heardBeyondWake ? effectiveSilence : triggerOnlySilenceSeconds
            if idleFor >= silenceLimit || escapedNoise || uttAge >= maxCommandSeconds {
                emitKind = "wake"
                emitText = combined
                emitAudioPath = savePCMIfAvailable(utterancePCM16, prefix: "wake")
                cooldownUntil = now.addingTimeInterval(0.6)
                toCancel = detachSessionLocked()
            }
        } else if idleFor >= idleTeardownSeconds || escapedNoise || rotAge >= sessionRotateSeconds {
            // No wake word detected -> silently tear down recognition task to save CPU
            toCancel = detachSessionLocked()
        }
        lock.unlock()

        toCancel.0?.endAudio()
        toCancel.1?.cancel()
        if let kind = emitKind, (emitText != nil && !emitText!.isEmpty) || emitAudioPath != nil {
            var obj: [String: Any] = ["type": kind, "text": emitText ?? ""]
            if let path = emitAudioPath { obj["audio_path"] = path }
            emit(obj)
        }
    }

    private func shutdown() {
        lock.lock()
        stopping = true
        let (req, task) = detachSessionLocked()
        lock.unlock()

        watchdog?.cancel()
        req?.endAudio()
        task?.cancel()
        audioEngine.stop()
        if tapInstalled {
            audioEngine.inputNode.removeTap(onBus: 0)
            tapInstalled = false
        }
        exit(0)
    }
}

// MARK: - Offline File Transcription (`transcribe`) & Short Enrollment Recorder (`record`)

func runTranscribeFile(path: String, locale: Locale, onDeviceOnly: Bool) {
    let url = URL(fileURLWithPath: path)
    guard FileManager.default.fileExists(atPath: path) else {
        emit(["type": "error", "code": "file_not_found", "message": "Audio file not found: \(path)"])
        exit(1)
    }
    guard let rec = SFSpeechRecognizer(locale: locale), rec.isAvailable else {
        emit(["type": "error", "code": "recognizer_unavailable", "message": "Speech recognizer unavailable for \(locale.identifier)"])
        exit(1)
    }
    let req = SFSpeechURLRecognitionRequest(url: url)
    req.requiresOnDeviceRecognition = onDeviceOnly && rec.supportsOnDeviceRecognition
    req.shouldReportPartialResults = false

    let sem = DispatchSemaphore(value: 0)
    var bestText = ""
    var errMsg: String? = nil
    rec.recognitionTask(with: req) { res, err in
        if let err {
            errMsg = err.localizedDescription
            sem.signal()
            return
        }
        if let res, res.isFinal {
            bestText = res.bestTranscription.formattedString.trimmingCharacters(in: .whitespacesAndNewlines)
            sem.signal()
        }
    }
    _ = sem.wait(timeout: .now() + 20.0)
    if let errMsg, bestText.isEmpty {
        emit(["type": "error", "code": "transcribe_error", "message": errMsg])
        exit(1)
    }
    emit(["type": "final", "text": bestText, "locale": locale.identifier])
    exit(0)
}

func runRecordClip(outPath: String, seconds: Double, micUID: String?) {
    let micStatus = AVCaptureDevice.authorizationStatus(for: .audio)
    if micStatus == .denied || micStatus == .restricted {
        emit(["type": "error", "code": "mic_denied", "message": "Microphone access denied."])
        exit(1)
    }
    let engine = AVAudioEngine()
    let input = engine.inputNode
    bindMicIfRequested(micUID, to: input)
    validateHardwareInput(input)

    let tapFmt = preferredTapFormat(for: input)
    let conv = FreefallPCM16Converter(from: tapFmt)
    let lock = NSLock()
    var pcm = Data()
    input.installTap(onBus: 0, bufferSize: 1024, format: tapFmt) { buffer, _ in
        let mono = ensureMonoPCMBuffer(buffer)
        lock.lock()
        if conv?.appendConverted(buffer, into: &pcm) != true {
            appendResampledPCM16Mono(mono, into: &pcm)
        }
        lock.unlock()
    }
    engine.prepare()
    do {
        try engine.start()
    } catch {
        emit(["type": "error", "code": "audio_start_failed", "message": error.localizedDescription])
        exit(1)
    }
    emit(["type": "recording_started", "seconds": seconds])
    Thread.sleep(forTimeInterval: max(1.0, min(12.0, seconds)))
    engine.stop()
    input.removeTap(onBus: 0)
    let ok = writePCM16WAV(pcmData: pcm, to: URL(fileURLWithPath: outPath))
    if ok {
        emit(["type": "recorded", "audio_path": outPath, "bytes": pcm.count])
        exit(0)
    } else {
        emit(["type": "error", "code": "write_failed", "message": "Failed to save recorded clip."])
        exit(1)
    }
}

// MARK: - CLI Entry Point

let args = Array(CommandLine.arguments.dropFirst())
let command = args.first ?? "status"
let localeId = parseFlag(args, "--locale", defaultValue: Locale.current.identifier)
let locale = Locale(identifier: localeId)
let micUIDRaw = parseFlag(args, "--mic-uid", defaultValue: "")
let micUID: String? = micUIDRaw.isEmpty ? nil : micUIDRaw
let saveDirRaw = parseFlag(args, "--save-utterance-dir", defaultValue: "")
let saveDir: String? = saveDirRaw.isEmpty ? nil : saveDirRaw

if command == "status" {
    let recognizer = SFSpeechRecognizer(locale: locale)
    emit([
        "type": "status",
        "locale": locale.identifier,
        "mic_auth": micAuthString(AVCaptureDevice.authorizationStatus(for: .audio)),
        "speech_auth": authString(SFSpeechRecognizer.authorizationStatus()),
        "recognizer_available": recognizer?.isAvailable ?? false,
        "on_device_supported": recognizer?.supportsOnDeviceRecognition ?? false,
        "input_devices": listCoreAudioInputDevices().map { ["uid": $0.uid, "name": $0.name, "is_default": $0.isDefault] }
    ])
    exit(0)
} else if command == "devices" {
    emit([
        "type": "devices",
        "devices": listCoreAudioInputDevices().map { ["uid": $0.uid, "name": $0.name, "is_default": $0.isDefault] }
    ])
    exit(0)
} else if command == "transcribe" {
    guard args.count >= 2 else {
        emit(["type": "error", "code": "missing_path", "message": "Usage: rivo-speech transcribe <wav_path> [--locale en-US]"])
        exit(2)
    }
    runTranscribeFile(path: args[1], locale: locale, onDeviceOnly: args.contains("--on-device-only"))
} else if command == "record" {
    guard args.count >= 2 else {
        emit(["type": "error", "code": "missing_path", "message": "Usage: rivo-speech record <wav_path> [--seconds 4.5]"])
        exit(2)
    }
    let secs = Double(parseFlag(args, "--seconds", defaultValue: "4.5")) ?? 4.5
    runRecordClip(outPath: args[1], seconds: secs, micUID: micUID)
} else if command == "listen" {
    let silence = Double(parseFlag(args, "--silence", defaultValue: "2.0")) ?? 2.0
    let maxSecs = Double(parseFlag(args, "--max-seconds", defaultValue: "180")) ?? 180.0
    let minDB = Double(parseFlag(args, "--min-db", defaultValue: "-42")) ?? -42.0
    let onDeviceOnly = args.contains("--on-device-only")
    let controller = SpeechController(
        locale: locale,
        silenceSeconds: silence,
        maxSeconds: maxSecs,
        minSpeechDB: minDB,
        micUID: micUID,
        saveDir: saveDir,
        onDeviceOnly: onDeviceOnly
    )
    controller.run()
} else if command == "wake" || command == "live" {
    let defaultPhrases = "hey rivo,ok rivo,okay rivo,rivo,hey revo,revo,hey reevo,reevo,rivoo,hey ribo,hey vivo,hey river,يا ريفو,ريفو"
    let rawPhrases = parseFlag(args, "--phrases", defaultValue: defaultPhrases)
    let phrases = rawPhrases.split(separator: ",").map(String.init)
    let onDeviceOnly = args.contains("--on-device-only")
    let initialMode = (command == "live" || args.contains("--open-mic")) ? "open" : "wake"
    let silence = Double(parseFlag(args, "--silence", defaultValue: "2.0")) ?? 2.0
    let triggerSilence = Double(parseFlag(args, "--trigger-silence", defaultValue: "4.5")) ?? 4.5
    let maxSecs = Double(parseFlag(args, "--max-seconds", defaultValue: "180")) ?? 180.0
    let minDB = Double(parseFlag(args, "--min-db", defaultValue: "-42")) ?? -42.0
    let controller = WakeController(
        locale: locale,
        phrases: phrases,
        onDeviceOnly: onDeviceOnly,
        initialMode: initialMode,
        silenceSeconds: silence,
        triggerOnlySilenceSeconds: triggerSilence,
        maxCommandSeconds: maxSecs,
        minSpeechDB: minDB,
        micUID: micUID,
        saveDir: saveDir
    )
    controller.run()
} else {
    emit(["type": "error", "code": "unknown_command", "message": "Usage: rivo-speech [status|devices|transcribe|record|listen|wake|live]"])
    exit(2)
}
