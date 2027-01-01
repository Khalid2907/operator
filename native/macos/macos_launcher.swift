// Native Mach-O bundle launcher for /Applications/Rivo.app
// Using a compiled Swift executable (instead of a bash script with `exec`) keeps
// `Rivo.app` (com.khalid.rivo) as the macOS TCC-responsible application for
// Accessibility, Screen Recording, Microphone, and Speech Recognition permissions.

import Foundation

let bundleURL = Bundle.main.bundleURL
let macosDir = bundleURL.appendingPathComponent("Contents/MacOS")
let info = Bundle.main.infoDictionary ?? [:]

let projectDir = (info["RivoProjectDir"] as? String)
    ?? (NSHomeDirectory() + "/AI & Automation/Agents/rivo")
let pythonPath = projectDir + "/.venv/bin/python"
let speechBin = macosDir.appendingPathComponent("rivo-speech").path
let computerBin = macosDir.appendingPathComponent("rivo-computer").path

// Forward explicit mode flags (--background, --hud, --ui), ignoring macOS Finder `-psn_*` args.
let forwarded = Array(CommandLine.arguments.dropFirst()).filter { !$0.hasPrefix("-psn_") }
let appArgs = forwarded.isEmpty ? ["--ui"] : forwarded

let proc = Process()
proc.executableURL = URL(fileURLWithPath: pythonPath)
proc.arguments = ["-m", "app.main"] + appArgs
proc.currentDirectoryURL = URL(fileURLWithPath: projectDir)

var env = ProcessInfo.processInfo.environment
env["RIVO_SPEECH_BIN"] = speechBin
env["RIVO_COMPUTER_BIN"] = computerBin
env["PYTHONUNBUFFERED"] = "1"
proc.environment = env

// Forward termination signals to the child Python UI so killing/restarting Rivo.app
// never leaves an orphaned Python window behind (which would break TCC attribution).
signal(SIGTERM, SIG_IGN)
signal(SIGINT, SIG_IGN)
let sigTermSource = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .global())
sigTermSource.setEventHandler {
    if proc.isRunning { proc.terminate() }
}
sigTermSource.resume()
let sigIntSource = DispatchSource.makeSignalSource(signal: SIGINT, queue: .global())
sigIntSource.setEventHandler {
    if proc.isRunning { proc.terminate() }
}
sigIntSource.resume()

do {
    try proc.run()
    proc.waitUntilExit()
    exit(proc.terminationStatus)
} catch {
    fputs("Failed to launch Rivo Python runtime at \(pythonPath): \(error)\n", stderr)
    exit(1)
}
