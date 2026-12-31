import AVFoundation
import Foundation
import Speech

// Rivo v2.0 — Native macOS Speech Helper
// Emits newline-delimited JSON events over stdout:
//   {"type":"ready","locale":"en-US","on_device":true}
//   {"type":"level","rms":0.34}
//   {"type":"partial","text":"..."}
//   {"type":"final","text":"..."}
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

        let request = SFSpeechAudioBufferRecognitionRequest()
        request.shouldReportPartialResults = true
        request.requiresOnDeviceRecognition = useOnDevice
        self.recognitionRequest = request

        let inputNode = audioEngine.inputNode
        // Enable Apple hardware voice processing (echo cancellation) when supported by the audio route.
        if #available(macOS 14.0, *) {
            try? inputNode.setVoiceProcessingEnabled(true)
        }
        // Use hardware inputFormat (not outputFormat!) to prevent AirPods / BT sample-rate mismatch crashes.
        let hwFormat = inputNode.inputFormat(forBus: 0)
        let format = (hwFormat.sampleRate > 0 && hwFormat.channelCount > 0)
            ? hwFormat
            : inputNode.outputFormat(forBus: 0)
        guard format.sampleRate > 0 && format.channelCount > 0 else {
            emit([
                "type": "error",
                "code": "invalid_audio_format",
                "message": "Microphone reported an invalid audio format (0 Hz). Check macOS Sound Input."
            ])
            exit(1)
        }

        inputNode.installTap(onBus: 0, bufferSize: 1024, format: format) { [weak self] buffer, _ in
            guard let self else { return }
            request.append(buffer)

            let rms = Self.computeRMS(buffer)
            let now = Date()
            self.lock.lock()
            let shouldEmit = now.timeIntervalSince(self.lastLevelEmit) >= 0.08
            if shouldEmit { self.lastLevelEmit = now }
            if rms > 0.025 {
                self.hasSpeech = true
                self.lastSpeechTime = now
            }
            self.lock.unlock()

            if shouldEmit {
                emit(["type": "level", "rms": round(min(1.0, rms * 4.0) * 1000.0) / 1000.0])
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
                    if !fallback.isEmpty {
                        self.complete(with: fallback)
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

    private static func computeRMS(_ buffer: AVAudioPCMBuffer) -> Double {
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
}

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
} else {
    emit(["type": "error", "code": "unknown_command", "message": "Usage: rivo-speech [status|listen]"])
    exit(2)
}
