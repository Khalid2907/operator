// rivo-computer — native macOS computer-use helper for Rivo.
//
// Single-shot CLI: `rivo-computer <command> [json-args]` -> prints one JSON object on stdout.
// Uses only built-in Apple frameworks (ApplicationServices/AX, CoreGraphics, AppKit, Vision, Carbon).
// Never bypasses macOS privacy controls: every capability checks TCC status first and reports
// `permission_required` instead of failing silently.

import AppKit
import ApplicationServices
import Carbon
import CoreGraphics
import Foundation
import Vision

// Tag applied to synthetic Rivo events (`"RIVO"` in ASCII hex) so listeners can distinguish them.
private let rivoEventUserData: Int64 = 0x5249564F

// MARK: - JSON helpers

func emit(_ obj: [String: Any]) -> Never {
    let data = (try? JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys])) ?? Data("{}".utf8)
    FileHandle.standardOutput.write(data)
    FileHandle.standardOutput.write(Data("\n".utf8))
    exit(0)
}

func fail(_ message: String, code: String = "error", extra: [String: Any] = [:]) -> Never {
    var obj: [String: Any] = ["ok": false, "error": message, "error_code": code]
    for (k, v) in extra { obj[k] = v }
    emit(obj)
}

func parseArgs() -> (String, [String: Any]) {
    let argv = CommandLine.arguments
    guard argv.count >= 2 else { fail("usage: rivo-computer <command> [json]", code: "usage") }
    var params: [String: Any] = [:]
    if argv.count >= 3, let data = argv[2].data(using: .utf8),
       let parsed = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
        params = parsed
    }
    return (argv[1], params)
}

// MARK: - Permissions

func accessibilityTrusted(prompt: Bool) -> Bool {
    let key = kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String
    return AXIsProcessTrustedWithOptions([key: prompt] as CFDictionary)
}

func screenCaptureGranted() -> Bool { CGPreflightScreenCaptureAccess() }

func requireAccessibility() {
    if !accessibilityTrusted(prompt: false) {
        fail(
            "Accessibility permission is not granted to the app running Rivo. Enable it in System Settings > Privacy & Security > Accessibility.",
            code: "permission_required",
            extra: ["permission": "accessibility"]
        )
    }
}

// MARK: - Apps & windows

func appInfo(_ app: NSRunningApplication) -> [String: Any] {
    [
        "name": app.localizedName ?? "",
        "bundle_id": app.bundleIdentifier ?? "",
        "pid": Int(app.processIdentifier),
        "active": app.isActive,
        "hidden": app.isHidden,
    ]
}

func frontmostApp() -> NSRunningApplication? { NSWorkspace.shared.frontmostApplication }

func findApp(name: String?, pid: Int?) -> NSRunningApplication? {
    if let pid = pid, let app = NSRunningApplication(processIdentifier: pid_t(pid)) { return app }
    if let name = name?.lowercased(), !name.isEmpty {
        return NSWorkspace.shared.runningApplications.first {
            ($0.localizedName ?? "").lowercased() == name || ($0.bundleIdentifier ?? "").lowercased() == name
        }
    }
    return frontmostApp()
}

func listWindows(onScreenOnly: Bool) -> [[String: Any]] {
    let opts: CGWindowListOption = onScreenOnly ? [.optionOnScreenOnly, .excludeDesktopElements] : [.optionAll]
    guard let info = CGWindowListCopyWindowInfo(opts, kCGNullWindowID) as? [[String: Any]] else { return [] }
    var out: [[String: Any]] = []
    for w in info {
        let layer = w[kCGWindowLayer as String] as? Int ?? 0
        if layer != 0 { continue }  // skip menu bar, dock, overlays
        let b = w[kCGWindowBounds as String] as? [String: Any] ?? [:]
        let width = b["Width"] as? Double ?? 0
        let height = b["Height"] as? Double ?? 0
        if width < 40 || height < 40 { continue }
        out.append([
            "window_id": w[kCGWindowNumber as String] as? Int ?? 0,
            "app": w[kCGWindowOwnerName as String] as? String ?? "",
            "pid": w[kCGWindowOwnerPID as String] as? Int ?? 0,
            // Titles are only visible when Screen Recording is granted (macOS privacy).
            "title": w[kCGWindowName as String] as? String ?? "",
            "bounds": ["x": b["X"] as? Double ?? 0, "y": b["Y"] as? Double ?? 0, "width": width, "height": height],
            "on_screen": w[kCGWindowIsOnscreen as String] as? Bool ?? false,
        ])
    }
    return out
}

// MARK: - Accessibility tree

func axAttr(_ el: AXUIElement, _ name: String) -> AnyObject? {
    var value: AnyObject?
    let err = AXUIElementCopyAttributeValue(el, name as CFString, &value)
    return err == .success ? value : nil
}

func axString(_ el: AXUIElement, _ name: String) -> String {
    guard let v = axAttr(el, name) else { return "" }
    if let s = v as? String { return s }
    if let n = v as? NSNumber { return n.stringValue }
    return ""
}

func axPoint(_ el: AXUIElement) -> CGPoint? {
    guard let v = axAttr(el, kAXPositionAttribute) else { return nil }
    var p = CGPoint.zero
    // swiftlint:disable:next force_cast
    if AXValueGetValue(v as! AXValue, .cgPoint, &p) { return p }
    return nil
}

func axSize(_ el: AXUIElement) -> CGSize? {
    guard let v = axAttr(el, kAXSizeAttribute) else { return nil }
    var s = CGSize.zero
    // swiftlint:disable:next force_cast
    if AXValueGetValue(v as! AXValue, .cgSize, &s) { return s }
    return nil
}

func axChildren(_ el: AXUIElement) -> [AXUIElement] {
    (axAttr(el, kAXChildrenAttribute) as? [AXUIElement]) ?? []
}

func axActions(_ el: AXUIElement) -> [String] {
    var names: CFArray?
    if AXUIElementCopyActionNames(el, &names) == .success, let arr = names as? [String] { return arr }
    return []
}

let secureRoles: Set<String> = ["AXSecureTextField"]
let editableTextRoles: Set<String> = ["AXTextField", "AXTextArea", "AXSearchField", "AXComboBox"]
let interestingRoles: Set<String> = [
    "AXButton", "AXCheckBox", "AXRadioButton", "AXPopUpButton", "AXMenuButton", "AXMenuItem",
    "AXMenuBarItem", "AXTextField", "AXTextArea", "AXSearchField", "AXComboBox", "AXSlider",
    "AXLink", "AXTab", "AXTabGroup", "AXCell", "AXRow", "AXStaticText", "AXImage", "AXDisclosureTriangle",
    "AXIncrementor", "AXSecureTextField", "AXWindow", "AXSheet", "AXToolbar", "AXList", "AXTable", "AXOutline",
]

/// Standard macOS NSSecureTextField reports role="AXTextField" + subrole="AXSecureTextField"!
/// Checking BOTH role and subrole prevents password field leaks and accidental writes.
func isSecureElement(role: String, subrole: String) -> Bool {
    secureRoles.contains(role) || secureRoles.contains(subrole)
}

func isSecureElement(_ el: AXUIElement) -> Bool {
    isSecureElement(role: axString(el, kAXRoleAttribute), subrole: axString(el, kAXSubroleAttribute))
}

func describe(_ el: AXUIElement, id: String, depth: Int) -> [String: Any] {
    let role = axString(el, kAXRoleAttribute)
    let subrole = axString(el, kAXSubroleAttribute)
    var node: [String: Any] = [
        "id": id,
        "role": role,
        "depth": depth,
    ]
    if !subrole.isEmpty { node["subrole"] = subrole }
    let title = axString(el, kAXTitleAttribute)
    if !title.isEmpty { node["title"] = String(title.prefix(160)) }
    let desc = axString(el, kAXDescriptionAttribute)
    if !desc.isEmpty { node["description"] = String(desc.prefix(160)) }
    let help = axString(el, kAXHelpAttribute)
    if !help.isEmpty { node["help"] = String(help.prefix(120)) }
    if isSecureElement(role: role, subrole: subrole) {
        node["secure"] = true
        node["value"] = "<secure field — value never read>"
    } else {
        let value = axString(el, kAXValueAttribute)
        if !value.isEmpty { node["value"] = String(value.prefix(200)) }
    }
    if let enabled = axAttr(el, kAXEnabledAttribute) as? Bool { node["enabled"] = enabled }
    if let focused = axAttr(el, kAXFocusedAttribute) as? Bool, focused { node["focused"] = true }
    if let p = axPoint(el), let s = axSize(el) {
        node["frame"] = ["x": Int(p.x), "y": Int(p.y), "width": Int(s.width), "height": Int(s.height)]
    }
    let actions = axActions(el)
    if !actions.isEmpty { node["actions"] = actions }
    return node
}

func label(of node: [String: Any]) -> String {
    for key in ["title", "description", "value", "help"] {
        if let s = node[key] as? String, !s.isEmpty { return s }
    }
    return ""
}

private let chromiumElectronHints: [String] = [
    "chrome", "chromium", "brave", "edge", "arc", "vivaldi", "opera",
    "discord", "slack", "vscode", "code", "cursor", "notion", "spotify",
    "figma", "whatsapp", "telegram", "electron", "antigravity",
]

func appRoot(_ app: NSRunningApplication) -> AXUIElement {
    let root = AXUIElementCreateApplication(app.processIdentifier)
    // Cap per-message IPC timeout so hung/unresponsive apps never stall Rivo.
    AXUIElementSetMessagingTimeout(root, 0.25)

    // Electron & Chromium apps expose empty AX trees until AXManualAccessibility is enabled.
    let ident = ((app.bundleIdentifier ?? "") + " " + (app.localizedName ?? "")).lowercased()
    if chromiumElectronHints.contains(where: { ident.contains($0) }) {
        AXUIElementSetAttributeValue(root, "AXManualAccessibility" as CFString, kCFBooleanTrue)
        AXUIElementSetAttributeValue(root, "AXEnhancedUserInterface" as CFString, kCFBooleanTrue)
    }
    return root
}

/// Walk the AX tree breadth-limited; ids are child-index paths ("w0.3.1") that can be re-resolved later.
func walkTree(app: NSRunningApplication, maxDepth: Int, maxNodes: Int, interactiveOnly: Bool) -> [[String: Any]] {
    let root = appRoot(app)
    var out: [[String: Any]] = []
    var windows = (axAttr(root, kAXWindowsAttribute) as? [AXUIElement]) ?? []
    if let focusedWin = axAttr(root, kAXFocusedWindowAttribute) {
        // swiftlint:disable:next force_cast
        let fw = focusedWin as! AXUIElement
        windows.removeAll { CFEqual($0, fw) }
        windows.insert(fw, at: 0)
    }
    var stack: [(AXUIElement, String, Int)] = []
    for (i, w) in windows.enumerated().reversed() { stack.append((w, "w\(i)", 0)) }
    if let menuBar = axAttr(root, kAXMenuBarAttribute) {
        // swiftlint:disable:next force_cast
        stack.insert((menuBar as! AXUIElement, "m", 0), at: 0)
    }
    while let (el, id, depth) = stack.popLast() {
        if out.count >= maxNodes { break }
        let node = describe(el, id: id, depth: depth)
        let role = node["role"] as? String ?? ""
        let isMenu = id.hasPrefix("m")
        let keep: Bool = {
            if !interactiveOnly { return true }
            if !interestingRoles.contains(role) { return false }
            if role == "AXStaticText" { return !(label(of: node).isEmpty) }
            return true
        }()
        if keep { out.append(node) }
        // Menu bar: only top-level items unless explicitly expanded (keeps output small).
        let childLimit = isMenu ? 1 : maxDepth
        if depth < childLimit {
            let kids = axChildren(el)
            for (i, c) in kids.enumerated().reversed() { stack.append((c, "\(id).\(i)", depth + 1)) }
        }
    }
    return out
}

func resolve(app: NSRunningApplication, id: String) -> AXUIElement? {
    let root = appRoot(app)
    var parts = id.split(separator: ".").map(String.init)
    guard let head = parts.first else { return nil }
    parts.removeFirst()
    var current: AXUIElement
    if head == "m" {
        guard let mb = axAttr(root, kAXMenuBarAttribute) else { return nil }
        // swiftlint:disable:next force_cast
        current = mb as! AXUIElement
    } else if head.hasPrefix("w"), let idx = Int(head.dropFirst()) {
        var windows = (axAttr(root, kAXWindowsAttribute) as? [AXUIElement]) ?? []
        if let focusedWin = axAttr(root, kAXFocusedWindowAttribute) {
            // swiftlint:disable:next force_cast
            let fw = focusedWin as! AXUIElement
            windows.removeAll { CFEqual($0, fw) }
            windows.insert(fw, at: 0)
        }
        guard idx < windows.count else { return nil }
        current = windows[idx]
    } else { return nil }
    for p in parts {
        guard let i = Int(p) else { return nil }
        let kids = axChildren(current)
        guard i < kids.count else { return nil }
        current = kids[i]
    }
    return current
}

/// Semantic search: find elements whose label contains `query` (case-insensitive), optionally filtered by role.
func findElements(app: NSRunningApplication, query: String, role: String?, limit: Int) -> [[String: Any]] {
    let nodes = walkTree(app: app, maxDepth: 25, maxNodes: 4000, interactiveOnly: true)
    let q = query.lowercased()
    var matches: [[String: Any]] = []
    for n in nodes {
        if let role = role, !role.isEmpty, (n["role"] as? String ?? "") != role { continue }
        let text = [n["title"], n["description"], n["value"], n["help"]]
            .compactMap { $0 as? String }.joined(separator: " ").lowercased()
        if text.contains(q) { matches.append(n) }
        if matches.count >= limit { break }
    }
    // Prefer exact label matches and actionable elements first.
    return matches.sorted { a, b in
        let ea = label(of: a).lowercased() == q ? 0 : 1
        let eb = label(of: b).lowercased() == q ? 0 : 1
        if ea != eb { return ea < eb }
        let aa = (a["actions"] as? [String] ?? []).contains("AXPress") ? 0 : 1
        let ab = (b["actions"] as? [String] ?? []).contains("AXPress") ? 0 : 1
        return aa < ab
    }
}

// MARK: - Keyboard Layout Resolution (Carbon TIS — supports Arabic / non-Latin layouts!)

let keyCodes: [String: CGKeyCode] = [
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12,
    "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23,
    "=": 24, "9": 25, "7": 26, "-": 27, "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34,
    "p": 35, "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44, "n": 45, "m": 46,
    ".": 47, "`": 50,
    "return": 36, "enter": 36, "tab": 48, "space": 49, "delete": 51, "backspace": 51, "escape": 53, "esc": 53,
    "forwarddelete": 117, "home": 115, "end": 119, "pageup": 116, "pagedown": 121,
    "left": 123, "right": 124, "down": 125, "up": 126,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100, "f9": 101,
    "f10": 109, "f11": 103, "f12": 111,
]

private func buildLayoutKeyMap(from source: TISInputSource) -> [String: CGKeyCode] {
    guard let rawPtr = TISGetInputSourceProperty(source, kTISPropertyUnicodeKeyLayoutData) else {
        return [:]
    }
    let cfData = Unmanaged<CFData>.fromOpaque(rawPtr).takeUnretainedValue()
    guard let bytePtr = CFDataGetBytePtr(cfData) else { return [:] }
    let layoutPtr = UnsafeRawPointer(bytePtr).assumingMemoryBound(to: UCKeyboardLayout.self)
    let kbdType = UInt32(LMGetKbdType())
    var map: [String: CGKeyCode] = [:]
    for code in UInt16(0)..<UInt16(128) {
        var deadKeyState: UInt32 = 0
        var chars = [UniChar](repeating: 0, count: 4)
        var actualLen = 0
        let status = UCKeyTranslate(
            layoutPtr,
            code,
            UInt16(kUCKeyActionDisplay),
            0,
            kbdType,
            OptionBits(kUCKeyTranslateNoDeadKeysBit),
            &deadKeyState,
            chars.count,
            &actualLen,
            &chars
        )
        if status == noErr && actualLen == 1 {
            let s = String(utf16CodeUnits: chars, count: 1).lowercased()
            if !s.isEmpty && map[s] == nil {
                map[s] = CGKeyCode(code)
            }
        }
    }
    return map
}

func resolveKeyCode(_ key: String) -> CGKeyCode? {
    let lower = key.lowercased()
    if lower.count > 1 {
        return keyCodes[lower]
    }
    // Single-character key: query active macOS layout first, then ASCII-capable fallback (for Arabic layouts).
    if let current = TISCopyCurrentKeyboardLayoutInputSource()?.takeRetainedValue() {
        let map = buildLayoutKeyMap(from: current)
        if let code = map[lower] { return code }
    }
    if let ascii = TISCopyCurrentASCIICapableKeyboardLayoutInputSource()?.takeRetainedValue() {
        let map = buildLayoutKeyMap(from: ascii)
        if let code = map[lower] { return code }
    }
    return keyCodes[lower]
}

// MARK: - Input (Private-State CGEvent + Hybrid AX Typing)

func makePrivateEventSource() -> CGEventSource? {
    let src = CGEventSource(stateID: .privateState)
    src?.localEventsSuppressionInterval = 0.0
    return src
}

func modifierFlags(_ mods: [String]) -> CGEventFlags {
    var flags: CGEventFlags = []
    for m in mods {
        switch m.lowercased() {
        case "command", "cmd": flags.insert(.maskCommand)
        case "shift": flags.insert(.maskShift)
        case "option", "alt": flags.insert(.maskAlternate)
        case "control", "ctrl": flags.insert(.maskControl)
        case "fn": flags.insert(.maskSecondaryFn)
        default: break
        }
    }
    return flags
}

func pressKey(_ key: String, mods: [String]) -> Bool {
    guard let code = resolveKeyCode(key) else { return false }
    let src = makePrivateEventSource()
    let flags = modifierFlags(mods)
    guard let down = CGEvent(keyboardEventSource: src, virtualKey: code, keyDown: true),
          let up = CGEvent(keyboardEventSource: src, virtualKey: code, keyDown: false) else { return false }
    down.flags = flags
    up.flags = flags
    down.setIntegerValueField(.eventSourceUserData, value: rivoEventUserData)
    up.setIntegerValueField(.eventSourceUserData, value: rivoEventUserData)
    down.post(tap: .cghidEventTap)
    usleep(12_000)
    up.post(tap: .cghidEventTap)
    return true
}

func tryAXInsertText(_ text: String) -> Bool {
    guard !text.contains("\n"), let app = frontmostApp() else { return false }
    let root = appRoot(app)
    guard let feObj = axAttr(root, kAXFocusedUIElementAttribute) else { return false }
    // swiftlint:disable:next force_cast
    let fe = feObj as! AXUIElement
    if isSecureElement(fe) { return false }
    let role = axString(fe, kAXRoleAttribute)
    guard editableTextRoles.contains(role) else { return false }

    let before = axString(fe, kAXValueAttribute)
    let err = AXUIElementSetAttributeValue(fe, kAXSelectedTextAttribute as CFString, text as CFString)
    if err != .success { return false }

    // Settle-poll briefly to verify the app accepted kAXSelectedTextAttribute (some Electron fields ignore it).
    for _ in 0..<4 {
        usleep(20_000)
        let after = axString(fe, kAXValueAttribute)
        if after != before && after.contains(text.prefix(16)) {
            return true
        }
    }
    return false
}

func typeUnicodeChunked(_ text: String) {
    let src = makePrivateEventSource()
    // Send in small UTF-16 chunks: works for English, Arabic, emoji, independent of keyboard layout.
    let utf16 = Array(text.utf16)
    var i = 0
    while i < utf16.count {
        let chunk = Array(utf16[i..<min(i + 16, utf16.count)])
        if let down = CGEvent(keyboardEventSource: src, virtualKey: 0, keyDown: true),
           let up = CGEvent(keyboardEventSource: src, virtualKey: 0, keyDown: false) {
            down.setIntegerValueField(.eventSourceUserData, value: rivoEventUserData)
            up.setIntegerValueField(.eventSourceUserData, value: rivoEventUserData)
            chunk.withUnsafeBufferPointer { buf in
                down.keyboardSetUnicodeString(stringLength: chunk.count, unicodeString: buf.baseAddress)
                up.keyboardSetUnicodeString(stringLength: chunk.count, unicodeString: buf.baseAddress)
            }
            down.post(tap: .cghidEventTap)
            up.post(tap: .cghidEventTap)
        }
        usleep(8_000)
        i += 16
    }
}

func typeText(_ text: String, multilineSafe: Bool) -> String {
    if !multilineSafe && tryAXInsertText(text) {
        return "ax_selected_text"
    }
    if multilineSafe && text.contains("\n") {
        let lines = text.components(separatedBy: "\n")
        for (idx, line) in lines.enumerated() {
            if !line.isEmpty {
                typeUnicodeChunked(line)
            }
            if idx + 1 < lines.count {
                // Shift+Return inserts a newline without prematurely submitting chat messages.
                _ = pressKey("return", mods: ["shift"])
                usleep(12_000)
            }
        }
        return "cgevent_multiline_safe"
    }
    typeUnicodeChunked(text)
    return "cgevent_unicode"
}

func mouseClick(at p: CGPoint, button: String, count: Int) {
    let src = makePrivateEventSource()
    let isRight = button == "right"
    let downType: CGEventType = isRight ? .rightMouseDown : .leftMouseDown
    let upType: CGEventType = isRight ? .rightMouseUp : .leftMouseUp
    let btn: CGMouseButton = isRight ? .right : .left
    if let move = CGEvent(mouseEventSource: src, mouseType: .mouseMoved, mouseCursorPosition: p, mouseButton: btn) {
        move.setIntegerValueField(.eventSourceUserData, value: rivoEventUserData)
        move.post(tap: .cghidEventTap)
    }
    usleep(30_000)
    for n in 1...max(1, count) {
        guard let down = CGEvent(mouseEventSource: src, mouseType: downType, mouseCursorPosition: p, mouseButton: btn),
              let up = CGEvent(mouseEventSource: src, mouseType: upType, mouseCursorPosition: p, mouseButton: btn) else { return }
        down.setIntegerValueField(.mouseEventClickState, value: Int64(n))
        up.setIntegerValueField(.mouseEventClickState, value: Int64(n))
        down.setIntegerValueField(.eventSourceUserData, value: rivoEventUserData)
        up.setIntegerValueField(.eventSourceUserData, value: rivoEventUserData)
        down.post(tap: .cghidEventTap)
        usleep(15_000)
        up.post(tap: .cghidEventTap)
        usleep(40_000)
    }
}

func scroll(dx: Int32, dy: Int32, at p: CGPoint?) {
    let src = makePrivateEventSource()
    if let p = p {
        if let move = CGEvent(mouseEventSource: src, mouseType: .mouseMoved, mouseCursorPosition: p, mouseButton: .left) {
            move.setIntegerValueField(.eventSourceUserData, value: rivoEventUserData)
            move.post(tap: .cghidEventTap)
        }
        usleep(20_000)
    }
    if let ev = CGEvent(scrollWheelEvent2Source: src, units: .line, wheelCount: 2, wheel1: dy, wheel2: dx, wheel3: 0) {
        ev.setIntegerValueField(.eventSourceUserData, value: rivoEventUserData)
        ev.post(tap: .cghidEventTap)
    }
}

// MARK: - OCR (Vision)

func ocr(path: String, languages: [String], fast: Bool) -> [String: Any] {
    guard let img = NSImage(contentsOfFile: path),
          let cg = img.cgImage(forProposedRect: nil, context: nil, hints: nil) else {
        fail("Could not load image at \(path)", code: "bad_image")
    }
    let req = VNRecognizeTextRequest()
    req.recognitionLevel = fast ? .fast : .accurate
    req.usesLanguageCorrection = true
    if !languages.isEmpty { req.recognitionLanguages = languages }
    let handler = VNImageRequestHandler(cgImage: cg, options: [:])
    do { try handler.perform([req]) } catch { fail("OCR failed: \(error.localizedDescription)", code: "ocr_failed") }
    let w = Double(cg.width), h = Double(cg.height)
    var lines: [[String: Any]] = []
    for obs in req.results ?? [] {
        guard let cand = obs.topCandidates(1).first else { continue }
        let bb = obs.boundingBox  // normalized, origin bottom-left
        lines.append([
            "text": cand.string,
            "confidence": Double(round(cand.confidence * 100) / 100),
            "box_px": [
                "x": Int(bb.minX * w), "y": Int((1 - bb.maxY) * h),
                "width": Int(bb.width * w), "height": Int(bb.height * h),
            ],
        ])
    }
    return ["ok": true, "image_width": Int(w), "image_height": Int(h), "lines": lines]
}

// MARK: - Commands

let (command, params) = parseArgs()

func displayInfo() -> [String: Any] {
    let main = CGMainDisplayID()
    let bounds = CGDisplayBounds(main)
    let scale = NSScreen.main?.backingScaleFactor ?? 1
    return [
        "width_points": Int(bounds.width), "height_points": Int(bounds.height),
        "scale": Double(scale), "display_count": NSScreen.screens.count,
    ]
}

switch command {
case "status":
    let prompt = params["prompt"] as? Bool ?? false
    let ax = accessibilityTrusted(prompt: prompt)
    var screen = screenCaptureGranted()
    if prompt && !screen { screen = CGRequestScreenCaptureAccess() }
    emit([
        "ok": true,
        "accessibility": ax,
        "screen_recording": screen,
        "secure_input_enabled": IsSecureEventInputEnabled(),
        "process": ProcessInfo.processInfo.processName,
        "pid": Int(ProcessInfo.processInfo.processIdentifier),
        "display": displayInfo(),
    ])

case "frontmost":
    guard let app = frontmostApp() else { fail("No frontmost app", code: "not_found") }
    var out: [String: Any] = [
        "ok": true,
        "app": appInfo(app),
        "secure_input_enabled": IsSecureEventInputEnabled(),
    ]
    if accessibilityTrusted(prompt: false) {
        let root = appRoot(app)
        if let fw = axAttr(root, kAXFocusedWindowAttribute) {
            // swiftlint:disable:next force_cast
            let win = fw as! AXUIElement
            out["window_title"] = axString(win, kAXTitleAttribute)
            if let p = axPoint(win), let s = axSize(win) {
                out["window_frame"] = ["x": Int(p.x), "y": Int(p.y), "width": Int(s.width), "height": Int(s.height)]
            }
        }
        if let fe = axAttr(root, kAXFocusedUIElementAttribute) {
            // swiftlint:disable:next force_cast
            out["focused_element"] = describe(fe as! AXUIElement, id: "focused", depth: 0)
        }
    }
    emit(out)

case "apps":
    let apps = NSWorkspace.shared.runningApplications
        .filter { $0.activationPolicy == .regular }
        .map(appInfo)
    emit(["ok": true, "apps": apps])

case "windows":
    emit(["ok": true, "windows": listWindows(onScreenOnly: params["on_screen_only"] as? Bool ?? true),
          "titles_visible": screenCaptureGranted()])

case "activate":
    let name = params["app"] as? String
    guard let app = findApp(name: name, pid: params["pid"] as? Int), name != nil || params["pid"] != nil else {
        fail("App is not running: \(name ?? "?")", code: "not_found")
    }
    let ok = app.activate(options: [.activateAllWindows])
    usleep(250_000)
    emit(["ok": ok, "app": appInfo(app), "frontmost": appInfo(frontmostApp() ?? app)])

case "tree":
    requireAccessibility()
    guard let app = findApp(name: params["app"] as? String, pid: params["pid"] as? Int) else {
        fail("App not found", code: "not_found")
    }
    let nodes = walkTree(
        app: app,
        maxDepth: params["max_depth"] as? Int ?? 12,
        maxNodes: params["max_nodes"] as? Int ?? 400,
        interactiveOnly: params["interactive_only"] as? Bool ?? true
    )
    emit(["ok": true, "app": appInfo(app), "count": nodes.count, "elements": nodes])

case "find":
    requireAccessibility()
    guard let app = findApp(name: params["app"] as? String, pid: params["pid"] as? Int) else {
        fail("App not found", code: "not_found")
    }
    let q = params["query"] as? String ?? ""
    if q.isEmpty { fail("query is required", code: "bad_args") }
    let res = findElements(app: app, query: q, role: params["role"] as? String, limit: params["limit"] as? Int ?? 10)
    emit(["ok": true, "app": appInfo(app), "matches": res])

case "press":
    requireAccessibility()
    guard let app = findApp(name: params["app"] as? String, pid: params["pid"] as? Int),
          let id = params["id"] as? String else { fail("app and id are required", code: "bad_args") }
    guard let el = resolve(app: app, id: id) else {
        fail("Element \(id) no longer exists (UI changed). Re-inspect the UI.", code: "stale_element")
    }
    let node = describe(el, id: id, depth: 0)
    if isSecureElement(el) {
        fail("Refusing to interact with secure password fields.", code: "secure_field")
    }
    let action = params["action"] as? String ?? "AXPress"
    let err = AXUIElementPerformAction(el, action as CFString)
    if err != .success {
        fail("AX action \(action) failed (code \(err.rawValue)).", code: "ax_action_failed", extra: ["element": node])
    }
    emit(["ok": true, "element": node, "action": action])

case "set_value":
    requireAccessibility()
    if IsSecureEventInputEnabled() {
        fail("macOS Secure Event Input is active (password/security field focused). Use request_human_handoff.", code: "secure_input")
    }
    guard let app = findApp(name: params["app"] as? String, pid: params["pid"] as? Int),
          let id = params["id"] as? String, let value = params["value"] as? String else {
        fail("app, id and value are required", code: "bad_args")
    }
    guard let el = resolve(app: app, id: id) else { fail("Element \(id) no longer exists.", code: "stale_element") }
    if isSecureElement(el) { fail("Refusing to write secure password fields.", code: "secure_field") }
    AXUIElementSetAttributeValue(el, kAXFocusedAttribute as CFString, kCFBooleanTrue)
    let err = AXUIElementSetAttributeValue(el, kAXValueAttribute as CFString, value as CFString)
    if err != .success { fail("Setting value failed (code \(err.rawValue)).", code: "ax_set_failed") }
    emit(["ok": true, "element": describe(el, id: id, depth: 0)])

case "click":
    requireAccessibility()
    guard let x = params["x"] as? Double, let y = params["y"] as? Double else { fail("x and y required", code: "bad_args") }
    mouseClick(at: CGPoint(x: x, y: y), button: params["button"] as? String ?? "left", count: params["count"] as? Int ?? 1)
    emit(["ok": true, "x": x, "y": y])

case "type":
    requireAccessibility()
    if IsSecureEventInputEnabled() {
        fail("macOS Secure Event Input is active (password/security field focused). Use request_human_handoff.", code: "secure_input")
    }
    if let app = frontmostApp() {
        let root = appRoot(app)
        if let feObj = axAttr(root, kAXFocusedUIElementAttribute) {
            // swiftlint:disable:next force_cast
            if isSecureElement(feObj as! AXUIElement) {
                fail("Focused input is a secure password field. Use request_human_handoff so the user types it.", code: "secure_field")
            }
        }
    }
    guard let text = params["text"] as? String else { fail("text required", code: "bad_args") }
    let multilineSafe = params["multiline_safe"] as? Bool ?? false
    let method = typeText(text, multilineSafe: multilineSafe)
    emit(["ok": true, "chars": text.count, "method": method])

case "key":
    requireAccessibility()
    guard let key = params["key"] as? String else { fail("key required", code: "bad_args") }
    let mods = params["modifiers"] as? [String] ?? []
    if !pressKey(key, mods: mods) { fail("Unknown key '\(key)'", code: "bad_args") }
    emit(["ok": true, "key": key, "modifiers": mods])

case "scroll":
    requireAccessibility()
    var p: CGPoint? = nil
    if let x = params["x"] as? Double, let y = params["y"] as? Double { p = CGPoint(x: x, y: y) }
    scroll(dx: Int32(params["dx"] as? Int ?? 0), dy: Int32(params["dy"] as? Int ?? -5), at: p)
    emit(["ok": true])

case "ocr":
    guard let path = params["path"] as? String else { fail("path required", code: "bad_args") }
    emit(ocr(path: path, languages: params["languages"] as? [String] ?? ["en-US", "ar-SA"], fast: params["fast"] as? Bool ?? false))

default:
    fail("Unknown command '\(command)'", code: "usage")
}
