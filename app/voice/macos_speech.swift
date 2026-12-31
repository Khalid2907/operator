import AVFoundation
import Foundation
import Speech

// Rivo v2.1 — Native macOS Speech & Always-On Wake-Word Helper
// Commands:
//   rivo-speech status [--locale en-US]
//   rivo-speech listen [--locale en-US] [--silence 1.6] [--max-seconds 25] [--on-device-only]
//   rivo-speech wake   [--locale en-US] [--phrases "hey rivo,rivo,..."] [--on-device-only]
//
// Emits newline-delimited JSON events over stdout:
//   {"type":"ready","locale":"en-US","on_device":true}
//   {"type":"level","rms":0.34}
//   {"type":"partial","text":"..."}
//   {"type":"final","text":"..."}
//   {"type":"wake_ready","locale":"en-US","on_device":true}
//   {"type":"wake","text":"Hey Rivo open Calculator"}
//   {"type":"wake_paused"} / {"type":"wake_resumed"}
//   {"type":"error","code":"...","message":"..."}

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

func validateHardwareInput(_ inputNode: AVAudioInputNode) {
    // Do NOT call setVoiceProcessingEnabled(true) on a mic-only tap: on Apple Silicon
    // MacBooks it switches AVAudioInputNode into 7-channel deinterleaved VPIO audio,
    // which SFSpeechAudioBufferRecognitionRequest silently fails on ("No speech detected").
    // Using format: nil on installTap lets CoreAudio match MacBook mic / AirPods seamlessly.
    let fmt = inputNode.outputFormat(forBus: 0)
    guard fmt.sampleRate > 0 && fmt.channelCount > 0 else {
        emit([
            "type": "error",
            "code": "invalid_audio_format",
            "message": "Microphone reported an invalid audio format (0 Hz). Check macOS Sound Input."
        ])
        exit(1)
    }
}

// MARK: - Single-Utterance Listener (`listen`)

final class SpeechController {
    private let locale: Locale
    private let silenceSeconds: Double
    private let maxSeconds: Double
    private let onDeviceOnly: Bool

    private let audioEngine = AVAudioEngine()
    private var recognitionRequest: SFSpeechAudioBufferRecognitionRequest?
    private var recognitionTask: SFSpeechRecognitionTask?
    private let lock = NSLock()

    private var latestTranscript = ""
    private var hasSpeech = false
    private var lastSpeechTime = Date()
    private var lastLevelEmit = Date.distantPast
    private var finishing = false
    private var finished = false
    private var timer: DispatchSourceTimer?

    init(locale: Locale, silenceSeconds: Double, maxSeconds: Double, onDeviceOnly: Bool) {
        self.locale = locale
        self.silenceSeconds = silenceSeconds
        self.maxSeconds = maxSeconds
        self.onDeviceOnly = onDeviceOnly
    }

    func run() {
        let (recognizer, useOnDevice) = ensurePermissionsAndRecognizer(
            locale: locale,
            onDeviceOnly: onDeviceOnly
        )

        let request = SFSpeechAudioBufferRecognitionRequest()
        request.shouldReportPartialResults = true
        request.requiresOnDeviceRecognition = useOnDevice
        request.contextualStrings = ["Rivo", "Hey Rivo", "Discord", "Safari", "Calculator", "handoff"]
        self.recognitionRequest = request

        let inputNode = audioEngine.inputNode
        validateHardwareInput(inputNode)

        inputNode.installTap(onBus: 0, bufferSize: 1024, format: nil) { [weak self] buffer, _ in
            guard let self else { return }
            let mono = ensureMonoPCMBuffer(buffer)
            request.append(mono)

            let rms = computeBufferRMS(mono)
            let now = Date()
            self.lock.lock()
            let shouldEmit = now.timeIntervalSince(self.lastLevelEmit) >= 0.08
            if shouldEmit { self.lastLevelEmit = now }
            if rms > 0.012 {
                self.hasSpeech = true
                self.lastSpeechTime = now
            }
            self.lock.unlock()

            if shouldEmit {
                emit(["type": "level", "rms": round(min(1.0, rms * 5.0) * 1000.0) / 1000.0])
            }
        }

        audioEngine.prepare()
        do {
            try audioEngine.start()
        } catch {
            inputNode.removeTap(onBus: 0)
            emit([
                "type": "error",
                "code": "audio_start_failed",
                "message": "Could not start microphone audio engine: \(error.localizedDescription)"
            ])
            exit(1)
        }

        emit([
            "type": "ready",
            "locale": locale.identifier,
            "on_device": useOnDevice
        ])

        self.recognitionTask = recognizer.recognitionTask(with: request) { [weak self] result, error in
            guard let self else { return }
            if let result {
                let text = result.bestTranscription.formattedString.trimmingCharacters(in: .whitespacesAndNewlines)
                self.lock.lock()
                if !text.isEmpty {
                    self.latestTranscript = text
                    self.hasSpeech = true
                    self.lastSpeechTime = Date()
                }
                let alreadyFinished = self.finished
                self.lock.unlock()

                if !alreadyFinished && !text.isEmpty {
                    if result.isFinal {
                        self.complete(with: text)
                    } else {
                        emit(["type": "partial", "text": text])
                    }
                }
            } else if let error {
                self.lock.lock()
                let fallback = self.latestTranscript
                let alreadyFinished = self.finished
                self.lock.unlock()
                if !alreadyFinished {
                    let msgLower = error.localizedDescription.lowercased()
                    if !fallback.isEmpty {
                        self.complete(with: fallback)
                    } else if msgLower.contains("no speech detected") || msgLower.contains("canceled") || msgLower.contains("cancelled") {
                        // Benign silence timeout from Apple Speech -> finish cleanly without error banner
                        self.complete(with: "")
                    } else {
                        emit([
                            "type": "error",
                            "code": "recognition_error",
                            "message": error.localizedDescription
                        ])
                        self.cleanupAndExit(code: 1)
                    }
                }
            }
        }

        // Listen for "stop" or EOF on stdin for instant Push-to-Talk release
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

        // Watchdog timer for auto-silence endpointing + max recording duration
        let startTime = Date()
        let t = DispatchSource.makeTimerSource(queue: DispatchQueue.global(qos: .utility))
        t.schedule(deadline: .now() + 0.15, repeating: 0.15)
        t.setEventHandler { [weak self] in
            guard let self else { return }
            let now = Date()
            self.lock.lock()
            let spoke = self.hasSpeech
            let idle = now.timeIntervalSince(self.lastSpeechTime)
            let total = now.timeIntervalSince(startTime)
            let isFinishing = self.finishing
            self.lock.unlock()

            if isFinishing { return }
            if total >= self.maxSeconds {
                self.beginFinalize(cancelled: false)
            } else if self.silenceSeconds > 0 && spoke && idle >= self.silenceSeconds {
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
        let current = latestTranscript
        lock.unlock()

        audioEngine.stop()
        audioEngine.inputNode.removeTap(onBus: 0)
        recognitionRequest?.endAudio()

        if cancelled {
            recognitionTask?.cancel()
            cleanupAndExit(code: 0)
            return
        }

        // Give Apple's recognizer up to 1.0s to deliver the final result, else emit latest partial
        DispatchQueue.global(qos: .userInitiated).asyncAfter(deadline: .now() + 1.0) { [weak self] in
            guard let self else { return }
            self.lock.lock()
            let text = self.latestTranscript.isEmpty ? current : self.latestTranscript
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
        lock.unlock()

        emit(["type": "final", "text": text])
        cleanupAndExit(code: 0)
    }

    private func cleanupAndExit(code: Int32) {
        timer?.cancel()
        audioEngine.stop()
        recognitionTask?.cancel()
        exit(code)
    }
}

// MARK: - Continuous Always-On Energy-Gated Wake-Word Listener (`wake`)

final class WakeController {
    private let locale: Locale
    private let phrases: [String]
    private let onDeviceOnly: Bool

    private var recognizer: SFSpeechRecognizer!
    private var useOnDevice = false

    private let audioEngine = AVAudioEngine()
    private var tapInstalled = false
    private let lock = NSLock()

    private var openMic: Bool
    private var paused = false
    private var stopping = false
    private var preRoll: [AVAudioPCMBuffer] = []
    private let maxPreRollBuffers = 14

    private var activeRequest: SFSpeechAudioBufferRecognitionRequest?
    private var activeTask: SFSpeechRecognitionTask?
    private var activeSessionId: Int = 0
    private var sessionStartedAt = Date.distantPast
    private var lastVoiceAt = Date.distantPast
    private var lastLevelEmit = Date.distantPast
    private var latestTranscript = ""
    private var wakeSpottedAt: Date? = nil
    private var cooldownUntil = Date.distantPast
    private var watchdog: DispatchSourceTimer?

    private let voiceThreshold: Double = 0.012
    private let openMicSilenceSeconds: Double = 1.05
    private let openMicMaxUtteranceSeconds: Double = 22.0
    private let idleTeardownSeconds: Double = 3.2
    private let maxSessionSeconds: Double = 45.0
    private let wakeCommandPauseSeconds: Double = 0.75
    private let maxWakeCaptureSeconds: Double = 6.0

    init(locale: Locale, phrases: [String], onDeviceOnly: Bool, openMic: Bool = false) {
        self.locale = locale
        self.phrases = phrases.map { $0.lowercased().trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty }
        self.onDeviceOnly = onDeviceOnly
        self.openMic = openMic
    }

    private func containsWakePhrase(_ text: String) -> Bool {
        let lower = text.lowercased()
        for phrase in phrases {
            if lower.contains(phrase) {
                return true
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
            "mode": openMic ? "open" : "wake"
        ])

        // Control commands on stdin: "pause", "resume", "mode open", "mode wake", "stop"
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            while let line = readLine(strippingNewline: true) {
                let cmd = line.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
                if cmd == "pause" {
                    self?.setPaused(true)
                } else if cmd == "resume" {
                    self?.setPaused(false)
                } else if cmd == "mode open" {
                    self?.setOpenMic(true)
                } else if cmd == "mode wake" {
                    self?.setOpenMic(false)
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
        validateHardwareInput(inputNode)
        inputNode.installTap(onBus: 0, bufferSize: 1024, format: nil) { [weak self] buffer, _ in
            self?.handleAudioBuffer(ensureMonoPCMBuffer(buffer))
        }
        tapInstalled = true
        audioEngine.prepare()
        do {
            try audioEngine.start()
        } catch {
            inputNode.removeTap(onBus: 0)
            tapInstalled = false
            emit([
                "type": "error",
                "code": "audio_start_failed",
                "message": "Could not start wake audio engine: \(error.localizedDescription)"
            ])
            exit(1)
        }
    }

    private func setOpenMic(_ enabled: Bool) {
        lock.lock()
        if openMic == enabled {
            lock.unlock()
            return
        }
        openMic = enabled
        let (req, task) = detachSessionLocked()
        lock.unlock()

        req?.endAudio()
        task?.cancel()
        emit(["type": "mode_changed", "mode": enabled ? "open" : "wake"])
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
        latestTranscript = ""
        wakeSpottedAt = nil
        activeSessionId += 1
        return (req, task)
    }

    private func handleAudioBuffer(_ buffer: AVAudioPCMBuffer) {
        let rms = computeBufferRMS(buffer)
        let now = Date()

        lock.lock()
        if paused || stopping {
            lock.unlock()
            return
        }
        if now < cooldownUntil {
            lock.unlock()
            return
        }

        if let req = activeRequest {
            let emitLevel = openMic && now.timeIntervalSince(lastLevelEmit) >= 0.09
            if emitLevel { lastLevelEmit = now }
            if rms >= voiceThreshold {
                lastVoiceAt = now
            }
            lock.unlock()
            req.append(buffer)
            if emitLevel {
                emit(["type": "level", "rms": round(min(1.0, rms * 5.0) * 1000.0) / 1000.0])
            }
            return
        }

        // Idle energy-gated mode: keep short rolling pre-roll so the first word isn't clipped
        if let copied = copyPCMBuffer(buffer) {
            preRoll.append(copied)
            if preRoll.count > maxPreRollBuffers {
                preRoll.removeFirst(preRoll.count - maxPreRollBuffers)
            }
        }

        if rms < voiceThreshold {
            lock.unlock()
            return
        }

        // Speech energy detected -> spin up on-device recognition task
        let req = SFSpeechAudioBufferRecognitionRequest()
        req.shouldReportPartialResults = true
        req.requiresOnDeviceRecognition = useOnDevice
        req.contextualStrings = ["Rivo", "Hey Rivo", "OK Rivo", "ريفو", "يا ريفو"] + phrases
        activeRequest = req
        activeSessionId += 1
        let sid = activeSessionId
        sessionStartedAt = now
        lastVoiceAt = now
        latestTranscript = ""
        wakeSpottedAt = nil
        let replay = preRoll
        preRoll.removeAll()
        lock.unlock()

        for buf in replay {
            req.append(buf)
        }
        req.append(buffer)

        let task = recognizer.recognitionTask(with: req) { [weak self] result, error in
            guard let self else { return }
            self.handleRecognitionCallback(sessionId: sid, result: result, error: error)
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

    private func handleRecognitionCallback(sessionId: Int, result: SFSpeechRecognitionResult?, error: Error?) {
        let now = Date()
        var emitType: String? = nil
        var emitText: String? = nil
        var partialToEmit: String? = nil
        var toCancel: (SFSpeechAudioBufferRecognitionRequest?, SFSpeechRecognitionTask?) = (nil, nil)

        lock.lock()
        guard sessionId == activeSessionId, !paused, !stopping else {
            lock.unlock()
            return
        }
        let isOpen = openMic
        if let result {
            let text = result.bestTranscription.formattedString.trimmingCharacters(in: .whitespacesAndNewlines)
            if !text.isEmpty {
                latestTranscript = text
                lastVoiceAt = now
                if !isOpen && wakeSpottedAt == nil && containsWakePhrase(text) {
                    wakeSpottedAt = now
                }
                if isOpen && !result.isFinal {
                    partialToEmit = text
                }
            }
            if result.isFinal {
                if isOpen {
                    if !latestTranscript.isEmpty {
                        emitType = "utterance"
                        emitText = latestTranscript
                        cooldownUntil = now.addingTimeInterval(0.6)
                    }
                } else if wakeSpottedAt != nil || containsWakePhrase(latestTranscript) {
                    emitType = "wake"
                    emitText = latestTranscript
                    cooldownUntil = now.addingTimeInterval(1.2)
                }
                toCancel = detachSessionLocked()
            }
        } else if error != nil {
            if isOpen && !latestTranscript.isEmpty {
                emitType = "utterance"
                emitText = latestTranscript
                cooldownUntil = now.addingTimeInterval(0.6)
            } else if !isOpen && wakeSpottedAt != nil && !latestTranscript.isEmpty {
                emitType = "wake"
                emitText = latestTranscript
                cooldownUntil = now.addingTimeInterval(1.2)
            }
            toCancel = detachSessionLocked()
        }
        lock.unlock()

        toCancel.0?.endAudio()
        toCancel.1?.cancel()
        if let partial = partialToEmit {
            emit(["type": "partial", "text": partial])
        }
        if let kind = emitType, let text = emitText, !text.isEmpty {
            emit(["type": kind, "text": text])
        }
    }

    private func tickWatchdog() {
        let now = Date()
        var emitType: String? = nil
        var emitText: String? = nil
        var toCancel: (SFSpeechAudioBufferRecognitionRequest?, SFSpeechRecognitionTask?) = (nil, nil)

        lock.lock()
        if paused || stopping || activeRequest == nil {
            lock.unlock()
            return
        }
        let isOpen = openMic
        let idleFor = now.timeIntervalSince(lastVoiceAt)
        let sessionAge = now.timeIntervalSince(sessionStartedAt)

        if isOpen {
            if !latestTranscript.isEmpty && (idleFor >= openMicSilenceSeconds || sessionAge >= openMicMaxUtteranceSeconds) {
                emitType = "utterance"
                emitText = latestTranscript
                cooldownUntil = now.addingTimeInterval(0.6)
                toCancel = detachSessionLocked()
            } else if latestTranscript.isEmpty && (idleFor >= idleTeardownSeconds || sessionAge >= maxSessionSeconds) {
                toCancel = detachSessionLocked()
            }
        } else if let spotted = wakeSpottedAt {
            let sinceWake = now.timeIntervalSince(spotted)
            // Wait briefly after the wake word to capture one-shot commands like "Hey Rivo open Calculator"
            if idleFor >= wakeCommandPauseSeconds || sinceWake >= maxWakeCaptureSeconds {
                emitType = "wake"
                emitText = latestTranscript
                cooldownUntil = now.addingTimeInterval(1.2)
                toCancel = detachSessionLocked()
            }
        } else if idleFor >= idleTeardownSeconds || sessionAge >= maxSessionSeconds {
            // No wake word heard -> tear down to save CPU or rotate before Apple's 60s limit
            toCancel = detachSessionLocked()
        }
        lock.unlock()

        toCancel.0?.endAudio()
        toCancel.1?.cancel()
        if let kind = emitType, let text = emitText, !text.isEmpty {
            emit(["type": kind, "text": text])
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

// MARK: - CLI Entry Point

let args = Array(CommandLine.arguments.dropFirst())
let command = args.first ?? "status"
let localeId = parseFlag(args, "--locale", defaultValue: Locale.current.identifier)
let locale = Locale(identifier: localeId)

if command == "status" {
    let recognizer = SFSpeechRecognizer(locale: locale)
    emit([
        "type": "status",
        "locale": locale.identifier,
        "mic_auth": micAuthString(AVCaptureDevice.authorizationStatus(for: .audio)),
        "speech_auth": authString(SFSpeechRecognizer.authorizationStatus()),
        "recognizer_available": recognizer?.isAvailable ?? false,
        "on_device_supported": recognizer?.supportsOnDeviceRecognition ?? false
    ])
    exit(0)
} else if command == "listen" {
    let silence = Double(parseFlag(args, "--silence", defaultValue: "1.6")) ?? 1.6
    let maxSecs = Double(parseFlag(args, "--max-seconds", defaultValue: "25")) ?? 25.0
    let onDeviceOnly = args.contains("--on-device-only")
    let controller = SpeechController(
        locale: locale,
        silenceSeconds: silence,
        maxSeconds: maxSecs,
        onDeviceOnly: onDeviceOnly
    )
    controller.run()
} else if command == "wake" || command == "live" {
    let defaultPhrases = "hey rivo,ok rivo,okay rivo,rivo,hey revo,revo,hey reevo,reevo,rivoo,hey ribo,hey vivo,hey river,يا ريفو,ريفو"
    let rawPhrases = parseFlag(args, "--phrases", defaultValue: defaultPhrases)
    let phrases = rawPhrases.split(separator: ",").map(String.init)
    let onDeviceOnly = args.contains("--on-device-only")
    let openMic = (command == "live") || args.contains("--open-mic")
    let controller = WakeController(
        locale: locale,
        phrases: phrases,
        onDeviceOnly: onDeviceOnly,
        openMic: openMic
    )
    controller.run()
} else {
    emit(["type": "error", "code": "unknown_command", "message": "Usage: rivo-speech [status|listen|wake|live]"])
    exit(2)
}
