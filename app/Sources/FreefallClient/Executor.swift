import AppKit
import ApplicationServices
import Foundation
import FreefallCore

/// What happened when one command ran.
public struct ExecOutcome: Sendable {
    public var ok: Bool
    public var error: String?
    /// How it was done: "ax-press", "ax-focus", "ax-insert", "ax-value", "ax-confirm", "pid-events",
    /// "hid-events", "dry-run", "virtual", "noop".
    public var via: String
    /// Session-clock time when the OS event (or AX call) was issued.
    public var postedAt: Double?
    /// AX read-back and other facts for `computer.command.results.observed`.
    public var observed: [String: String]
    /// The OS events this command maps to (always filled, also in dry-run).
    public var planned: [OSEvent]
    /// Global point the companion should fly to, if any.
    public var cursor: CGPoint?
    /// For the user only (client log, pill), never sent to the brain: may
    /// name other apps, e.g. "Blocked by Slack".
    public var localNote: String?
    /// `point #N`: the element's frame now (global points), for the overlay.
    /// Local only, never sent.
    public var area: CGRect?

    public init(ok: Bool, error: String? = nil, via: String, postedAt: Double? = nil, observed: [String: String] = [:],
                planned: [OSEvent] = [], cursor: CGPoint? = nil)
    {
        self.ok = ok
        self.error = error
        self.via = via
        self.postedAt = postedAt
        self.observed = observed
        self.planned = planned
        self.cursor = cursor
    }

    public var observedJSON: JSONValue {
        var o: [String: JSONValue] = ["via": .string(via)]
        for (k, v) in observed { o[k] = .string(v) }
        return .object(o)
    }
}

/// Runs parsed commands in one of three modes.
///
/// * dry-run: plans OS events, posts nothing.
/// * background: AX first (press, focus, insert text, confirm), else
///   `CGEventPostToPid` to the target app; the real pointer never moves.
/// * drive: real `CGEventPost` to the HID stream (moves the pointer).
///
/// Tracks held keys and buttons and releases them on stop, NACK or crash.
/// Every posted event carries `Freefall.eventTag`.
public final class Executor {
    public var mode: InputMode
    /// App name or bundle id to aim background input at; nil = the app under the point.
    public var targetApp: String?
    public let poster: EventPoster
    public let clock: SessionClock
    public private(set) var held = HeldState()
    /// Where the last posted pointer event went, and where the held mouse
    /// button went down (global points). A stop lets go there, not over
    /// whatever the pointer was dragged onto.
    var lastPoint: CGPoint?
    public private(set) var pressedAt: CGPoint?
    /// Our own pid, never targeted.
    let ownPID = ProcessInfo.processInfo.processIdentifier
    /// Where the last pid-targeted command went (keyboard follows the last click).
    public private(set) var lastPID: pid_t?
    /// Background mode tries AX before events. Off = always CGEventPostToPid.
    public var preferAX = true
    /// OS events actually posted (not planned), for proofs and tests.
    public private(set) var postedCount = 0
    /// Element focused by the last background click, used by `type`.
    var lastFocused: AXNode?
    /// Only the next command can use a verified background Cmd+A.
    private(set) var selectedAll: SelectedAll?
    /// Drive mode with a target app refuses clicks that would land on another
    /// app's window. Sessions set this from the capture mode: on in Private
    /// mode, off when the whole screen is shared (the agent may act on any window).
    public var restrictClicksToTarget = true
    /// Drive mode with a target app: every on-screen window that can take the
    /// click now, front to back, marked when the target owns it; nil when the
    /// target is not running. Replaceable in tests.
    public lazy var windowStack: () -> [StackedWindow]? = { [unowned self] in
        guard let name = self.targetApp, let pid = Apps.find(name)?.processIdentifier else { return nil }
        guard let info = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] else {
            return []
        }
        let own = OwnWindows.snapshot()
        return Self.clickStack(info, target: pid, own: self.ownPID, ownClickThrough: own.clickThrough, ownTakingClicks: own.takingClicks)
    }

    /// The windows a HID click can land on, front to back, from
    /// CGWindowListCopyWindowInfo rows (already front to back, all layers):
    /// floating panels, banners, the Dock, menus and popovers count like any
    /// window, so another app's on top of the target blocks the point. Rows
    /// with alpha 0 are dropped. Freefall's own windows are dropped only when
    /// they ignore mouse events (`ownClickThrough`, by window number), and
    /// the parts of those that still take clicks (`ownTakingClicks`, Quartz
    /// global points) go on top as blocking.
    static func clickStack(_ info: [[String: Any]], target pid: pid_t, own: pid_t,
                           ownClickThrough: Set<Int>, ownTakingClicks: [CGRect]) -> [StackedWindow] {
        var out = ownTakingClicks.map {
            StackedWindow(x: Double($0.minX), y: Double($0.minY), w: Double($0.width), h: Double($0.height), isTarget: false, owner: "Freefall")
        }
        for w in info {
            guard let b = w[kCGWindowBounds as String] as? [String: CGFloat] else { continue }
            if let a = (w[kCGWindowAlpha as String] as? NSNumber)?.doubleValue, a <= 0 { continue }
            let owner = (w[kCGWindowOwnerPID as String] as? NSNumber)?.int32Value
            if owner == own, let n = (w[kCGWindowNumber as String] as? NSNumber)?.intValue, ownClickThrough.contains(n) { continue }
            out.append(StackedWindow(x: Double(b["X"] ?? 0), y: Double(b["Y"] ?? 0), w: Double(b["Width"] ?? 0), h: Double(b["Height"] ?? 0),
                                     isTarget: owner == pid && owner != own, owner: w[kCGWindowOwnerName as String] as? String))
        }
        return out
    }
    /// The `off_target_window` error line for the brain, plus a note for the
    /// user only. Another app's name never goes to the brain or a model: the
    /// error says just "blocked by another app's window", and the owner's name
    /// (kCGWindowOwnerName; "Window Server" for the menu bar) goes into the
    /// local note for the client log and the pill.
    static func offTarget(app: String, blocker: StackedWindow?) -> (error: String, localNote: String?) {
        guard let blocker else {
            return ("off_target_window: that point is not on a visible part of \(app)'s windows (a gap or the border "
                + "around them); aim inside a visible part of the app", nil)
        }
        let name = blocker.owner.flatMap { $0.isEmpty ? nil : $0 }
        return ("off_target_window: blocked by another app's window", name.map { "Blocked by \($0)" } ?? "Blocked by another window")
    }

    /// The real pointer (Quartz points), where a press without a point lands.
    public var pointerLocation: () -> (x: Double, y: Double) = {
        let p = CGEvent(source: nil)?.location ?? .zero
        return (Double(p.x), Double(p.y))
    }

    /// The frontmost app's pid: where drive-mode key events land.
    public var frontmostPID: () -> pid_t? = { Apps.frontmost?.processIdentifier }
    /// Private mode: the process instance capture is bound to (the app the
    /// user shares). The session sets it; nil falls back to the target app
    /// by name, taken once per command.
    public var boundTarget: () -> ProcessIdentity? = { nil }
    /// The process instance is still the one running under its pid.
    public var targetAlive: (ProcessIdentity) -> Bool = { ProcessIdentity.stillBound($0, current: ProcessIdentity.of($0.pid)) }

    func keyTarget() -> ProcessIdentity? {
        if let bound = boundTarget() { return bound }
        return targetApp.flatMap { Apps.find($0)?.processIdentifier }.flatMap { ProcessIdentity.of($0) }
    }

    struct TargetLeftFront: Error {}
    /// Keys refused before they are posted; `message` is the outcome's error.
    struct RefusedKeys: Error { let message: String }
    /// Fork: a macOS prompt came up while a line ran (`refusesPrompt`).
    struct RefusedPrompt: Error { let message: String }
    /// Fork: the text would reach a password field (`refusesText`).
    struct RefusedText: Error { let message: String }
    func textRefused(_ why: String, planned: [OSEvent], cursor: CGPoint?) -> ExecOutcome {
        var out = ExecOutcome(ok: false, error: why, via: "none", planned: planned, cursor: cursor)
        (out.localNote, secureInputNote) = (secureInputNote, nil)
        return out
    }
    static let sessionChordRefused = "bad_command: system chord (lock, log out or Force Quit) is never sent"
    static let appOnlyChordRefused = "bad_command: system shortcut (app search, app switcher, screenshot, Dock, "
        + "VoiceOver or a focus key) is not sent while keys go only to the shared app"
    static let modifiedTypeRefused = "bad_command: text is not typed while cmd or control is held (it would run "
        + "shortcuts); release them first"
    /// Chords loginwindow handles even when posted to one process (control+cmd+q
    /// posted to one pid locked a Mac): refused in every acting mode.
    static let sessionChords: [Set<String>] = [
        ["control", "cmd", "q"], ["cmd", "shift", "q"], ["cmd", "option", "shift", "q"],
        ["cmd", "option", "escape"], ["cmd", "option", "shift", "escape"],
    ]
    /// System shortcuts refused where keys go only to the shared app (Private
    /// Drive, Background), whether or not posting to a process reaches the
    /// system: app search, the app switcher, screenshots, the Dock, VoiceOver
    /// and the keyboard focus keys (menu bar, Dock, status menus).
    static let appOnlyChords: [Set<String>] = [
        ["cmd", "space"], ["cmd", "option", "space"], ["cmd", "tab"], ["cmd", "shift", "tab"],
        ["cmd", "option", "d"], ["cmd", "f5"], ["cmd", "option", "f5"],
        ["control", "f2"], ["control", "f3"], ["control", "f8"],
    ] + ["3", "4", "5"].flatMap { k -> [Set<String>] in [["cmd", "shift", k], ["cmd", "shift", "control", k]] }
    /// The chord as compared: names normalized, right-hand modifiers as left,
    /// fn and globe dropped (only control, cmd, option, shift and the main key count).
    static func chordKeys(_ keys: [String]) -> Set<String> {
        Set(keys.compactMap { name in
            let k = Keys.normalize(name) ?? name.lowercased()
            let base = k.hasPrefix("right") && k != "right" ? String(k.dropFirst(5)) : k
            return base == "fn" || base == "globe" ? nil : base
        })
    }
    /// Why these keys down together are never sent, or nil.
    static func refusedChord(_ keys: [String], appOnly: Bool) -> String? {
        let set = chordKeys(keys)
        if sessionChords.contains(set) { return sessionChordRefused }
        return appOnly && appOnlyChords.contains(set) ? appOnlyChordRefused : nil
    }
    static func isSessionChord(_ keys: [String]) -> Bool { sessionChords.contains(chordKeys(keys)) }
    /// Keys go only to the shared app: Private Drive and Background.
    var keysStayInApp: Bool { mode == .background || (mode == .drive && targetApp != nil && restrictClicksToTarget) }
    /// cmd or control is down, so typed text would run shortcuts.
    var shortcutModifierHeld: Bool { !Self.chordKeys(held.keys).isDisjoint(with: ["cmd", "control"]) }
    static let shortcutFlags = (Keys.modifierFlags["cmd"] ?? 0) | (Keys.modifierFlags["control"] ?? 0)
    /// Private Drive: the shared app's pid once keys went to it.
    private(set) var keyPID: pid_t?
    static func isKey(_ e: OSEvent) -> Bool { e.kind == .keyDown || e.kind == .keyUp || e.kind == .unicode }
    static let keysOffTarget = "target_not_front: the shared app is not in front; keys would reach another app"
    static let targetChanged = "target_changed: the shared app left the front while typing; stopped and released held keys"
    /// How long drive mode waits for the target to come forward after a click.
    public var frontmostWait: Double = 0.5
    /// How long `axType` polls `AXValue` after an AX write returns success, so
    /// asynchronous AX trees (Chromium/Electron `contenteditable`) settle before
    /// falling back to key events (which would otherwise insert a duplicate copy).
    public var axTypeSettleTimeout: Double = 0.2
    /// Fork, Drive only: how long typed text gets to show in the field before it counts as not confirmed.
    public var driveSettleTimeout: Double = 0.8
    /// Fork, Drive's scoped capture: true when a press, release or scroll would land on something the
    /// picture does not show (another window, the Dock, a gap). `seenWindows`: what the frame the line was
    /// planned on showed. Set by the session.
    var offScope: ((_ planned: [OSEvent], _ seen: Set<Int>?, _ pointer: (x: Double, y: Double)) -> Bool)?
    var seenWindows: Set<Int>?
    static let hiddenWindow = "hidden_window: that point is not in the window the screenshot shows"
    static let typeUnverified = "type_unverified: the field does not show the text"
    static let typeJoined = "type_joined: the text went in directly against text that was there"
    static let caretUnplaced = "caret_unplaced: the caret did not move to the top of the message, so nothing was typed"
    static let pressUnverified = "press_unverified: the app did not confirm the press"
    var axTypeSleep: (useconds_t) -> Void = { usleep($0) }
    /// Fork: Stop, or the user's own input, ended the line this executor is on. Stop waits for the input queue
    /// (`ClientSession.halt`), so every wait and read here asks. Set by the session for each line.
    var stopRequested: () -> Bool = { false }
    static let stoppedLine = "stopped"
    /// Fork: where text would go now (TextTarget.swift). nil: nothing here reaches the Mac. Replaceable in tests.
    var textTarget: (() -> SecureFieldMask.TextTarget)?
    /// Fork: the macOS prompt a line would answer now (SystemPrompt.swift). nil: nothing here reaches the Mac.
    var promptAt: ((_ planned: [OSEvent], _ held: [String], _ node: pid_t?) -> SystemPrompt?)?
    /// Fork: refuse the prompt with this text by its own button (SystemPrompt.refuse). nil: nothing here reaches the Mac.
    var refusePrompt: ((_ text: String) -> SystemPrompt.Refused)?
    /// Fork: the prompt with this window closes. Replaceable in tests.
    var promptCloses: (_ window: Int) -> Bool = { _ in true }
    /// Fork: the macOS prompts on the screen, to click a control beside them. Replaceable in tests.
    var promptWindows: () -> [ScopeWindow] = { [] }
    /// Fork: the app in front is another copy of the app this task works in (FrontScope.strange). Set by the session.
    var strangeFront: () -> Bool = { false }
    /// The text of the one prompt the running line may answer.
    var allowedPrompt: String?
    /// When something last ran that can move the focus.
    var focusMovedAt = -1e6
    var uptime: () -> Double = { ProcessInfo.processInfo.systemUptime }
    /// Which app takes secure input: for the user only.
    var secureInputNote: String?
    /// Waits 20 ms; false: stop waiting, the line was ended.
    func goesOn() -> Bool {
        if stopRequested() { return false }
        axTypeSleep(20_000)
        return !stopRequested()
    }

    public init(mode: InputMode, targetApp: String? = nil, poster: EventPoster? = nil, clock: SessionClock = SessionClock()) {
        self.mode = mode
        self.targetApp = targetApp
        // Dry-run and Guide never get a poster that can reach the OS.
        self.poster = poster ?? (mode == .dryRun || mode == .guide ? RecordingPoster() : CGEventPoster())
        self.clock = clock
        // Only events that reach the Mac can reach a password field.
        if self.poster is CGEventPoster {
            textTarget = { [unowned self] in self.liveTextTarget() }
            editedField = { [unowned self] in self.liveEditedField() }
            webField = { [unowned self] in self.liveWebField() }
            promptAt = { [unowned self] in SystemPrompt.live($0, held: $1, node: $2, pointer: self.pointerLocation()) }
            refusePrompt = { [unowned self] in SystemPrompt.refuse($0, goesOn: self.goesOn) }
            promptCloses = { [unowned self] in SystemPrompt.closes($0, goesOn: self.goesOn) }
            promptWindows = { DriveScope.prompts(FrontScope.shared.rows()) }
        }
    }

    public var inputBackend: String {
        switch mode {
        case .dryRun, .guide: return "none"
        case .background: return "ax+pid"
        case .drive: return "cgevent"
        }
    }

    /// Guide mode's refusal, for every command that is not guide-safe.
    public static let guideRefusal = "guide_mode: Guide never acts; point, circle or say instead"

    // MARK: - Target resolution

    public func targetPID(at point: CGPoint?) -> pid_t? {
        if let name = targetApp {
            return Apps.find(name)?.processIdentifier
        }
        if let p = point, let pid = Apps.pidAt(p, excluding: [ownPID]) { return pid }
        if let path = launchingPath {
            // A Background `open` of an app still launching: its keys wait for
            // it, and never go to the app used before or the one in front.
            guard let pid = waitRunning(path) else { return nil }
            launchingPath = nil
            lastPID = pid
            return pid
        }
        if let last = lastPID { return last }
        if let f = Apps.frontmost?.processIdentifier, f != ownPID { return f }
        return nil
    }

    // MARK: - Execute

    /// Marks the time this executor acts, so nothing it posts can approve
    /// the confirmation pill.
    var injected = InjectedInput.shared

    public func execute(_ cmd: Command, mapping: Mapping?) -> ExecOutcome {
        injected.begin()
        defer { injected.end() }
        let selection = selectedAll
        selectedAll = nil
        // Guide never acts: refused before planning, so nothing is posted or held.
        if mode == .guide && !cmd.isGuideSafe {
            return ExecOutcome(ok: false, error: Self.guideRefusal, via: "none")
        }
        // Lock, log out and Force Quit chords: never, whatever the mode or the
        // path (AX, pid or HID), including keys held earlier. Where keys go only
        // to the shared app, no system shortcut either. Text typed while cmd or
        // control is held would be shortcuts too.
        if mode != .dryRun && mode != .guide {
            if case .press(let keys) = cmd, let why = Self.refusedChord(held.keys + keys, appOnly: keysStayInApp) {
                return ExecOutcome(ok: false, error: why, via: "none")
            }
            if case .type = cmd, shortcutModifierHeld {
                return ExecOutcome(ok: false, error: Self.modifiedTypeRefused, via: "none")
            }
        }
        if cmd.element != nil {  // only executeElement acts on table ids
            return ExecOutcome(ok: false, error: "bad_command: element commands need an element table", via: "none")
        }
        if case .open(let name) = cmd {
            defer { focusMovedAt = uptime() }
            return open(name)
        }
        // The picture travels with the wire command; the session calls copyPicture.
        if case .copyRegion = cmd { return copyPicture(nil) }
        var planHeld = held
        let planned: [OSEvent]
        do {
            planned = try EventPlanner.plan(cmd, mapping: mapping, held: &planHeld)
        } catch {
            return ExecOutcome(ok: false, error: "no_frame_mapping", via: "none")
        }
        let cursor: CGPoint? = cmd.point.flatMap { p in
            mapping.map { m in let g = m.toGlobal(Double(p.x), Double(p.y)); return CGPoint(x: g.x, y: g.y) }
        }
        if cmd.isShow {  // points and ink: the overlay draws them, in every mode
            return ExecOutcome(ok: true, via: "overlay", postedAt: clock.now(), cursor: cursor)
        }
        switch mode {
        case .guide:
            // Only guide-safe commands get here, and they plan no input
            // (a wait plans a sleep, which the session runs off this queue).
            return ExecOutcome(ok: true, via: "noop", postedAt: clock.now(), cursor: cursor)
        case .dryRun:
            held = planHeld
            for e in planned { try? poster.post(e, to: .system) }
            return ExecOutcome(ok: true, via: cmd.isMutating || cursor != nil ? "dry-run" : "noop", postedAt: clock.now(),
                               planned: planned, cursor: cursor)
        case .drive:
            if let named = allowedPrompt, let refusePrompt, case .press(let keys) = cmd, keys.map({ Keys.normalize($0) ?? $0 }) == ["escape"] {
                switch refusePrompt(named) {
                case .closed: return ExecOutcome(ok: true, via: "ax", postedAt: clock.now(), planned: planned, cursor: cursor)
                case .gone: return ExecOutcome(ok: false, error: SystemPrompt.gone + named, via: "none", planned: planned, cursor: cursor)
                case .stays: return ExecOutcome(ok: false, error: SystemPrompt.stays + named, via: "ax", planned: planned, cursor: cursor)
                case .noButton(let window):  // the key itself, but only when this prompt has the keyboard: never into the app behind it
                    guard let p = promptAt?(planned, held.keys, nil), SystemPrompt.same(p.text, named) else {
                        return ExecOutcome(ok: false, error: SystemPrompt.stays + named, via: "none", planned: planned, cursor: cursor)
                    }
                    self.refusePrompt = nil
                    defer { self.refusePrompt = refusePrompt }
                    var out = execute(cmd, mapping: mapping)
                    if out.ok, !promptCloses(window) { (out.ok, out.error) = (false, SystemPrompt.stays + named) }
                    return out
                }
            }
            if let prompt = refusesPrompt(planned) {
                return ExecOutcome(ok: false, error: SystemPrompt.code + prompt.text, via: "none", planned: planned, cursor: cursor)
            }
            // A release without a point (`release_mouse`) always goes through.
            if targetApp != nil, restrictClicksToTarget, planned.contains(where: { $0.kind == .mouseDown || $0.kind == .scroll || ($0.kind == .mouseUp && $0.x != nil) }) {
                // HID events land on the frontmost window under the point:
                // refuse any where that is not the target app's.
                guard let stack = windowStack() else {
                    return ExecOutcome(ok: false, error: "no_target_app", via: "none", planned: planned, cursor: cursor)
                }
                if let off = CaptureSource.offTarget(planned, stack: stack, pointer: pointerLocation()) {
                    let msg = Self.offTarget(app: targetApp ?? "the target app", blocker: off.blocker)
                    var out = ExecOutcome(ok: false, error: msg.error, via: "none", planned: planned, cursor: cursor)
                    out.localNote = msg.localNote
                    return out
                }
            }
            if let offScope, planned.contains(where: { $0.kind == .mouseDown || $0.kind == .scroll || ($0.kind == .mouseUp && $0.x != nil) }),
               offScope(planned, seenWindows, pointerLocation()) {
                return ExecOutcome(ok: false, error: Self.hiddenWindow, via: "none", planned: planned, cursor: cursor)
            }
            // Private mode: HID keys go to whatever app is in front, and focus
            // can move between the chunks of one long `type`. Each key down
            // and each typed chunk first checks the bound target is still the
            // frontmost app; on a change nothing more is typed and held keys
            // are let go. (Whole-display Drive acts on any app, as before.)
            // Keys go to the shared app's process, not the HID stream, so a
            // panel that takes keyboard focus while the app stays in front
            // (Spotlight, Alfred, the emoji picker) and system shortcuts
            // (screenshots) never get them. Clicks stay HID events.
            var keyGuard: (() -> Bool)?
            var keysTo: PostTarget?
            if targetApp != nil, restrictClicksToTarget {
                if planned.contains(where: { $0.kind == .keyDown || $0.kind == .unicode }) {
                    guard let target = keyTarget() else {
                        releaseAll()  // keys an earlier `hold` line left down
                        return ExecOutcome(ok: false, error: "no_target_app", via: "none", planned: planned, cursor: cursor)
                    }
                    // A click just before may still be bringing it forward: wait
                    // for the first key only, never once anything was typed.
                    guard waitFrontmost(target.pid), targetAlive(target) else {
                        releaseAll()
                        return ExecOutcome(ok: false, error: Self.keysOffTarget, via: "none", planned: planned, cursor: cursor)
                    }
                    keyGuard = { [unowned self] in self.frontmostPID() == target.pid && self.targetAlive(target) }
                    keyPID = target.pid
                }
                // A release goes where its key went down.
                keysTo = keyPID.map { .process($0) }
            }
            if planned.contains(where: { $0.kind == .keyDown || $0.kind == .unicode }), strangeFront() {
                return ExecOutcome(ok: false, error: Self.hiddenWindow, via: "none", planned: planned, cursor: cursor)
            }
            // Fork: nothing of it goes out when a password field would take the text, not even a Shift.
            if planned.contains(where: { Self.entersText($0, held: held.keys) }), let why = refusesText() {
                return textRefused(why, planned: planned, cursor: cursor)
            }
            // Fork: text typed into a web page is read back; pages drop, reorder or reject keys.
            if case .type = cmd, let why = startOfBody() {
                return ExecOutcome(ok: false, error: why, via: "none", planned: planned, cursor: cursor)
            }
            let typed = readBack(cmd)
            // Fork: any other field too says what it holds before and after an edit.
            let editing = offScope == nil ? nil : Self.edit(cmd, held: held).flatMap { e in editedField?().map { (e, $0, $0.text()) } }
            // The checks above can take a while: a Stop during them types nothing.
            if stopRequested() { return ExecOutcome(ok: false, error: Self.stoppedLine, via: "none", planned: planned, cursor: cursor) }
            let t = clock.now()
            do {
                try postAll(planned, to: .system, keysTo: keysTo, beforeKey: keyGuard)
            } catch is TargetLeftFront {
                // Keys stop only on the pid path, so what went out went to the pid.
                return ExecOutcome(ok: false, error: Self.targetChanged, via: keysTo != nil ? "pid-events" : "hid-events",
                                   postedAt: t, planned: planned, cursor: cursor)
            } catch let refused as RefusedKeys {
                return ExecOutcome(ok: false, error: refused.message, via: "none", planned: planned, cursor: cursor)
            } catch let refused as RefusedText {
                return textRefused(refused.message, planned: planned, cursor: cursor)
            } catch let refused as RefusedPrompt {
                return ExecOutcome(ok: false, error: refused.message, via: "hid-events", planned: planned, cursor: cursor)
            } catch {
                return ExecOutcome(ok: false, error: "\(error)", via: "hid-events", planned: planned, cursor: cursor)
            }
            // Keys posted to the shared app's process are not HID events.
            let via = planned.isEmpty ? "noop"
                : keysTo != nil && planned.allSatisfy({ Self.isKey($0) || $0.kind == .sleep }) ? "pid-events" : "hid-events"
            var out = ExecOutcome(ok: true, via: via, postedAt: t, planned: planned, cursor: cursor)
            if let typed { confirm(typed, &out) }
            if out.ok, let (edit, field, before) = editing { settle(edit, field, before: before, confirmed: typed != nil, &out) }
            switch cmd {
            case .click:
                let p = planned.last { $0.x != nil && $0.y != nil }
                (clickedAt, typedBefore) = (p.map { CGPoint(x: $0.x ?? 0, y: $0.y ?? 0) }, nil)
            case .type(let text): (clickedAt, typedBefore) = (nil, text)
            case .wait, .move: break
            default: (clickedAt, typedBefore) = (nil, nil)
            }
            return out
        case .background:
            return background(cmd, planned: planned, planHeld: planHeld, cursor: cursor, selection: selection)
        }
    }

    // MARK: typing into web pages (fork)

    /// One text to confirm after its keys went out: where to read and what was there before.
    struct ReadBack {
        var text: String
        var before: String
        var read: () -> String?
        /// The page takes the keys elsewhere (Google Docs' hidden field): nothing to read is no failure.
        var mayHide = false
        /// The text piece by piece, to tell a join from two lines the field's value runs together. nil: `read`.
        var pieces: () -> String? = { nil }
        /// A multi-line field, where text stuck to other text is a mistake.
        var area = false
    }

    /// Set while a `type #N` runs: the field it names.
    var pendingBody: AXTextField?
    /// The multi-line web field that is about to take text. Tests replace it.
    lazy var bodyField: () -> AXTextField? = { [unowned self] in
        guard let node = self.webField(), node.role == "AXTextArea", !node.isSecure else { return nil }
        return Self.body(node)
    }

    /// A message body's lines. A page may give its value without line breaks; its pieces of text still tell them apart.
    static func bodyText(value: String?, pieces: [String]?) -> String? {
        if let value, value.trimmingCharacters(in: .whitespacesAndNewlines).contains(where: \.isNewline) { return value }
        return pieces.map { $0.joined(separator: "\n") } ?? value
    }

    static func body(_ node: AXNode) -> AXTextField {
        var f = AXTextField(node)
        f.readValue = { bodyText(value: node.timed { $0.value }, pieces: staticText(node)) }
        return f
    }

    /// Before text goes into a message body that holds only a signature: put the caret at the top. A click
    /// may have landed on the "--" line (run 20261222-235910: "--Test 4: ..."). Moves the caret only; text
    /// that is there stays, a selection is left alone. An error: it could not, and nothing was typed.
    func startOfBody() -> String? {
        guard mode == .drive, offScope != nil, held.isEmpty, let f = pendingBody ?? bodyField(), let raw = f.readValue(),
              let signature = ComposeBody.signatureStart(raw), (f.readRange()?.length ?? 0) == 0 else { return nil }
        let up = { self.execute(.press(keys: ["cmd", "up"]), mapping: nil).ok }
        /// true: at the top; false: elsewhere; nil: the page does not say.
        func atTop(_ limit: Int) -> Bool? {
            var last: Bool?
            for _ in 0..<10 {
                if stopRequested() { return false }
                if let r = f.readRange() {
                    last = r.length == 0 && r.location <= limit
                    if last == true { return true }
                }
                guard goesOn() else { return false }
            }
            return last
        }
        let limit = max(0, signature - 1)
        guard up() else { return Self.caretUnplaced }
        if atTop(limit) == false {
            guard !stopRequested() else { return Self.stoppedLine }
            _ = f.setRange(NSRange(location: 0, length: 0))
            guard atTop(limit) == true else { return Self.caretUnplaced }
        }
        if signature == 0 {  // no empty line above the signature: make one (a line break, never a submit)
            guard execute(.press(keys: ["shift", "return"]), mapping: nil).ok, up() else { return Self.caretUnplaced }
            axTypeSleep(40_000)
        }
        return nil
    }

    /// Set while a `type #N` does its own read-back.
    var pendingRead: ReadBack?
    /// The focused field when it is part of a web page. Like `editedField` it looks only with a poster that reaches the Mac.
    var webField: () -> AXNode? = { nil }
    func liveWebField() -> AXNode? {
        guard let node = focusedField(), let pid = Apps.frontmost?.processIdentifier else { return nil }
        return Self.inWebPage(node, pid: pid) ? node : nil
    }
    /// The field an edit goes to, of any app. nil without a poster that reaches the Mac: a test must never read,
    /// or select text in, the field that has the focus on this Mac. Tests set their own.
    var editedField: (() -> EditedField?)?

    /// The text field with the focus, once a click before it has moved the focus there.
    func focusedField() -> AXNode? {
        if CGEventPoster.refuses { return nil }
        // Right after a click the page still names the field that had the focus before.
        for i in 0..<15 {
            if stopRequested() { return nil }
            if let pid = Apps.frontmost?.processIdentifier, let node = AXNode.application(pid: pid).timed({ $0.focused }), node.timed({ $0.isText }),
               clickedAt.map({ p in node.frame?.contains(p) ?? true }) ?? true || i == 14 {
                if i == 14 { clickedAt = nil }  // asked long enough: the focused field it is
                return node
            }
            if clickedAt == nil || !goesOn() { return nil }
        }
        return nil
    }
    /// Where the last line clicked, when nothing ran since.
    var clickedAt: CGPoint?
    /// The text the last line typed, when nothing but typing ran since.
    var typedBefore: String?

    func readBack(_ cmd: Command) -> ReadBack? {
        guard case .type(let text) = cmd else { return nil }
        if let r = pendingRead { return r }
        guard mode == .drive, offScope != nil, let node = webField(), !node.isSecure else { return nil }
        return Self.readBack(text, node)
    }

    static func readBack(_ text: String, _ node: AXNode) -> ReadBack {
        let f = node.frame
        return ReadBack(text: text, before: fieldText(node) ?? "", read: {
            // A page may swap the field for a new one while typing: then the focused one speaks.
            if !node.role.isEmpty { return fieldText(node) }
            return AXNode.application(pid: node.pid).focused.flatMap { $0.isText && !$0.isSecure ? fieldText($0) : nil }
        }, mayHide: f.map { $0.width < 12 || $0.height < 8 || $0.minX < -1000 } ?? true,
           pieces: { staticText(node).map { $0.joined(separator: "\n") } }, area: node.role == "AXTextArea")
    }

    /// A field's text: its value, else (a rich editor without one) the text inside it.
    static func fieldText(_ node: AXNode) -> String? {
        let value = node.timed { $0.value }
        if let value, !TypedText.clean(value).isEmpty { return value }
        return staticText(node)?.joined(separator: " ") ?? value
    }

    static func staticText(_ node: AXNode) -> [String]? {
        var parts: [String] = []
        var stack = Array(node.children.reversed())
        var seen = 0
        // An app that hangs answers each read late: the whole walk gets half a second, so Stop never waits long.
        let until = ProcessInfo.processInfo.systemUptime + 0.5
        while let n = stack.popLast(), seen < 200, ProcessInfo.processInfo.systemUptime < until {
            seen += 1
            n.timed { n in
                if n.isSecure { return }
                if n.role == "AXStaticText", let v = n.value { parts.append(v) }
                stack.append(contentsOf: n.children.reversed())
            }
        }
        return parts.isEmpty ? nil : parts
    }

    /// Poll until the field shows the text; then `observed.value`. Otherwise `type_unverified`: the keys
    /// went out, so nothing is ever typed again here.
    func confirm(_ r: ReadBack, _ out: inout ExecOutcome) {
        var last: String?
        var result = TypedText.Result.unchanged
        let polls = max(1, Int((driveSettleTimeout / 0.02).rounded()))
        for i in 0..<polls {
            if stopRequested() {  // nobody reads this answer any more
                out.observed["readback"] = "stopped"
                return
            }
            last = r.read()
            if let last { result = TypedText.check(r.text, before: r.before, after: last) }
            if result == .landed { break }
            if i < polls - 1 { axTypeSleep(20_000) }
        }
        // A Return in the text can submit and empty the field; a hidden field says nothing.
        let silent = last == nil || (result == .unchanged && r.mayHide) || r.text.contains(where: \.isNewline)
        if result == .landed, r.area, let shown = r.pieces() ?? last, TypedText.joined(r.text, after: shown, own: typedBefore) {
            out.ok = false
            out.error = Self.typeJoined
            out.observed["readback"] = "joined"
        } else if result == .landed {
            out.observed["value"] = Self.short(last ?? "", 200)
        } else if silent {
            out.observed["readback"] = "none"
        } else {
            out.ok = false
            out.error = Self.typeUnverified
            out.observed["readback"] = result == .unchanged ? "unchanged" : "different"
        }
    }

    /// `node` is in a web page, or anywhere in a browser (its address bar completes what is typed).
    static func inWebPage(_ node: AXNode, pid: pid_t) -> Bool {
        if FrontScope.shared.isBrowser(pid) { return true }
        var p: AXNode? = node
        let until = ProcessInfo.processInfo.systemUptime + 0.5
        for _ in 0..<40 {
            guard let n = p, ProcessInfo.processInfo.systemUptime < until else { return false }
            let (role, parent) = n.timed { ($0.role, $0.parent) }
            if role == "AXWebArea" { return true }
            if role == "AXWindow" || role == "AXApplication" { return false }
            p = parent
        }
        return false
    }

    /// `type #N` in a web page: focus the field, make sure it has the focus, and type with real keys. Setting
    /// the text through accessibility shows it in the page while the page's own code never hears of it
    /// (run 20261222-224840: address and subject on screen, neither in the message).
    func typeIntoWebField(_ text: String, node: AXNode, app: AXNode, pid: pid_t, mapping: Mapping?, axOnly: Bool,
                          focus: () -> Bool, clickCenter: () -> ExecOutcome) -> ExecOutcome {
        func hasFocus() -> Bool {
            var p = app.timed { $0.focused }
            for _ in 0..<12 {
                guard let n = p, !stopRequested() else { return false }
                if CFEqual(n.element, node.element) { return true }
                p = n.timed { $0.parent }
            }
            return false
        }
        let already = hasFocus()
        if !node.isSecure {
            pendingRead = Self.readBack(text, node)
            if node.role == "AXTextArea" { pendingBody = Self.body(node) }
        }
        defer { (pendingRead, pendingBody) = (nil, nil) }
        return typeIntoElement(text, pid: pid, mapping: mapping, focus: {
            guard !already else { return true }
            guard focus() else { return false }
            for _ in 0..<15 where !hasFocus() {
                guard goesOn() else { return false }
            }
            guard hasFocus() else { return false }
            // Typing goes on after what is there, never into the middle of it. A message with a signature or a
            // quoted text below: the page's own place for the caret, or startOfBody.
            if let n = node.value?.utf16.count, n > 0, !ComposeBody.hasTail(Self.bodyText(value: node.value, pieces: Self.staticText(node)) ?? "") { _ = AXTextField(node).setRange(NSRange(location: n, length: 0)) }
            return true
        }, axOnly: axOnly, axInsert: { nil }, clickCenter: clickCenter)
    }

    /// `beforeKey`: checked before each key down and unicode chunk; false
    /// stops the batch (held keys are released) with `TargetLeftFront`.
    /// `keysTo`: where key and unicode events go instead of `target`
    /// (Private Drive: the shared app's pid).
    func postAll(_ evs: [OSEvent], to target: PostTarget, keysTo: PostTarget? = nil, beforeKey: (() -> Bool)? = nil) throws {
        var typed = false
        do {
            for e in evs {
                if e.kind == .keyDown || e.kind == .unicode, stopRequested() || beforeKey?() == false || strangeFront() { throw TargetLeftFront() }
                // Lock, log out and Force Quit chords reach loginwindow even when
                // posted to one process: never, in any acting mode, however the
                // keys were held. Nor system shortcuts where keys stay in the
                // app, nor text while cmd or control is down.
                if e.kind == .keyDown, let key = e.key, let why = Self.refusedChord(held.keys + [key], appOnly: keysStayInApp) {
                    throw RefusedKeys(message: why)
                }
                if e.kind == .unicode, shortcutModifierHeld || e.flags & Self.shortcutFlags != 0 {
                    throw RefusedKeys(message: Self.modifiedTypeRefused)
                }
                // Fork: a prompt can come up between two pieces of text or before a click lands.
                if e.kind == .keyDown || e.kind == .unicode || e.kind == .mouseDown, let prompt = refusesPrompt([e]) {
                    throw RefusedPrompt(message: SystemPrompt.opened + prompt.text)
                }
                // Fork: asked again for every piece, last thing before it goes out.
                if Self.entersText(e, held: held.keys) {
                    if let why = refusesText() {
                        if why == Self.stoppedLine { throw TargetLeftFront() }
                        throw RefusedText(message: typed ? Self.passwordField + ": partly" : why)
                    }
                    typed = true
                }
                try poster.post(e, to: Self.isKey(e) ? keysTo ?? target : target)
                if Self.movesFocus(e, held: held.keys) { focusMovedAt = uptime() }
                if e.kind != .sleep { postedCount += 1 }
                let at = e.x.flatMap { x in e.y.map { CGPoint(x: x, y: $0) } }
                // Track only events actually posted, including partial chords and drags.
                switch e.kind {
                case .keyDown:
                    if let key = e.key, !held.keys.contains(key) { held.keys.append(key) }
                case .keyUp: held.keys.removeAll { $0 == e.key }
                case .mouseDown:
                    held.button = e.button
                    pressedAt = at ?? lastPoint  // `hold mouse` goes down where the last move left the pointer
                case .mouseUp:
                    held.button = nil
                    pressedAt = nil
                default: break
                }
                if let at { lastPoint = at }
            }
        } catch {
            releaseAll()
            throw error
        }
    }

    func background(_ cmd: Command, planned: [OSEvent], planHeld: HeldState, cursor: CGPoint?, selection: SelectedAll?) -> ExecOutcome {
        func fail(_ why: String) -> ExecOutcome { ExecOutcome(ok: false, error: why, via: "none", planned: planned, cursor: cursor) }

        switch cmd {
        case .say, .done, .note, .taskAdd, .taskActivate, .taskDone:
            return ExecOutcome(ok: true, via: "noop", postedAt: clock.now(), planned: planned)
        case .wait(let ms):
            usleep(useconds_t(max(0, ms)) * 1000)
            return ExecOutcome(ok: true, via: "noop", postedAt: clock.now(), planned: planned)
        case .inspect:
            guard let p = cursor, let pid = targetPID(at: p) else { return fail("no_target_app") }
            let node = AXNode.application(pid: pid).element(at: p)
            return ExecOutcome(ok: true, via: "ax-read", postedAt: clock.now(), observed: node?.summary ?? [:], planned: planned, cursor: cursor)
        default:
            break
        }

        guard let pid = targetPID(at: cursor) else { return fail("no_target_app") }
        if !held.isEmpty && lastPID != pid {
            releaseAll()
            return fail("target_changed")
        }
        lastPID = pid
        launchingPath = nil  // a click on another app names where keys go now
        if let selection, case .type(let text) = cmd {
            return replaceSelection(selection, text: text, pid: pid, requested: nil, planned: planned)
        }
        let app = AXNode.application(pid: pid)

        // AX first.
        switch preferAX ? cmd : .wait(ms: 0) {
        case .click(_, _, let button, let count) where button == .left && count == 1:
            if let p = cursor, let hit = app.elementOrDeepest(at: p) {
                if let out = axClick(hit, planned: planned, cursor: p) { return out }
            }
        case .type(let text):
            if let out = axType(text, app: app, planned: planned) { return out }
        case .press(let keys) where Self.isSelectAll(keys, held: planHeld):
            if let node = app.focused, node.pid == pid, node.isText, !node.isSecure {
                guard let process = ProcessIdentity.of(pid) else { return fail("stale_target") }
                return selectAll(field: AXTextField(node), pid: pid, planned: planned) { requested in
                    guard ProcessIdentity.stillBound(process, current: ProcessIdentity.of(pid)),
                          let focused = app.focused, focused.pid == pid, CFEqual(focused.element, node.element),
                          focused.isText, !focused.isSecure, focused.enabled else { return false }
                    return requested.map { CFEqual($0.element, focused.element) } ?? true
                }
            }
        case .press(let keys) where keys.count == 1:
            if let out = axPress(keys[0], app: app, planned: planned) { return out }
        default:
            break
        }

        // Fallback: events to the process; the real pointer stays put.
        let t = clock.now()
        do {
            try postAll(planned, to: .process(pid))
        } catch let refused as RefusedKeys {
            return fail(refused.message)
        } catch {
            return fail("\(error)")
        }
        var observed: [String: String] = ["pid": String(pid)]
        if let f = app.focused { observed.merge(f.summary.mapValues { $0 }, uniquingKeysWith: { a, _ in a }) }
        return ExecOutcome(ok: true, via: planned.isEmpty ? "noop" : "pid-events", postedAt: t, observed: observed, planned: planned, cursor: cursor)
    }

    /// Press a button-like element, or focus a text element.
    func axClick(_ hit: AXNode, planned: [OSEvent], cursor: CGPoint) -> ExecOutcome? {
        var node: AXNode? = hit
        for _ in 0..<4 {
            guard let n = node else { break }
            if n.isText {
                let t = clock.now()
                guard n.set(kAXFocusedAttribute, kCFBooleanTrue) else { return nil }
                lastFocused = n
                var obs = n.summary
                obs["focused"] = String(AXNode.application(pid: n.pid).focused.map { CFEqual($0.element, n.element) } ?? false)
                return ExecOutcome(ok: true, via: "ax-focus", postedAt: t, observed: obs, planned: planned, cursor: cursor)
            }
            if AXNode.pressRoles.contains(n.role), n.actions.contains(kAXPressAction) {
                let t = clock.now()
                guard n.perform(kAXPressAction) else { return nil }
                return ExecOutcome(ok: true, via: "ax-press", postedAt: t, observed: n.summary, planned: planned, cursor: cursor)
            }
            node = n.parent
        }
        return nil
    }

    /// Testable seam for `axType`: wraps the AX attributes of one focused text field.
    struct AXTextField {
        var isSecure: Bool
        var readValue: () -> String?
        var isSettable: (String) -> Bool
        var set: (String, String) -> Bool
        var summary: () -> [String: String]
        var readRange: () -> NSRange? = { nil }
        var setRange: (NSRange) -> Bool = { _ in false }

        init(_ node: AXNode) {
            isSecure = node.isSecure
            readValue = { node.value }
            isSettable = { node.isSettable($0) }
            set = { node.set($0, $1 as CFString) }
            summary = { node.summary }
            readRange = {
                guard let raw = node.attr(kAXSelectedTextRangeAttribute), CFGetTypeID(raw) == AXValueGetTypeID() else { return nil }
                var r = CFRange()
                guard AXValueGetValue(raw as! AXValue, .cfRange, &r) else { return nil }
                return NSRange(location: r.location, length: r.length)
            }
            setRange = { range in
                var r = CFRange(location: range.location, length: range.length)
                guard let value = AXValueCreate(.cfRange, &r) else { return false }
                return node.set(kAXSelectedTextRangeAttribute, value)
            }
        }

        init(isSecure: Bool = false, readValue: @escaping () -> String?, isSettable: @escaping (String) -> Bool,
             set: @escaping (String, String) -> Bool, summary: @escaping () -> [String: String] = { ["role": "AXTextArea"] })
        {
            self.isSecure = isSecure
            self.readValue = readValue
            self.isSettable = isSettable
            self.set = set
            self.summary = summary
        }
    }

    struct SelectedAll {
        let pid: pid_t
        let field: AXTextField
        let matchesFocus: (AXNode?) -> Bool
        let range: NSRange
        let valueHash: Int  // detect edits without retaining the field's text
    }

    static func isSelectAll(_ keys: [String], held: HeldState) -> Bool {
        held.isEmpty && keys.count == 2 && keys.contains("a") && (keys.contains("cmd") || keys.contains("rightcmd"))
    }

    /// A background app can ignore posted shortcuts. Verify the selection
    /// in the field before acknowledging Cmd+A.
    func selectAll(field: AXTextField, pid: pid_t, planned: [OSEvent], matchesFocus: @escaping (AXNode?) -> Bool) -> ExecOutcome {
        selectedAll = nil
        let t = clock.now()
        guard !field.isSecure, matchesFocus(nil), let value = field.readValue() else {
            return ExecOutcome(ok: false, error: "stale_target", via: "none")
        }
        let range = NSRange(location: 0, length: value.utf16.count)
        guard field.isSettable(kAXSelectedTextRangeAttribute), field.setRange(range), field.readRange() == range else {
            return ExecOutcome(ok: false, error: "selection_unverified", via: "none")
        }
        selectedAll = SelectedAll(pid: pid, field: field, matchesFocus: matchesFocus, range: range, valueHash: value.hashValue)
        return ExecOutcome(ok: true, via: "ax-select-all", postedAt: t, planned: planned)
    }

    /// Refocusing can collapse the selection. Replace in place and check the
    /// whole result, even when the original text already matched.
    func replaceSelection(_ selection: SelectedAll, text: String, pid: pid_t, requested: AXNode?, planned: [OSEvent]) -> ExecOutcome {
        let field = selection.field
        guard mode == .background, preferAX, held.isEmpty, selection.pid == pid, selection.matchesFocus(requested),
              let value = field.readValue(), value.utf16.count == selection.range.length,
              value.hashValue == selection.valueHash, field.readRange() == selection.range else {
            return ExecOutcome(ok: false, error: "stale_target", via: "none")
        }
        let t = clock.now()
        let expected = Self.normalizeAXText(text)
        guard let attribute = [kAXSelectedTextAttribute, kAXValueAttribute].first(where: field.isSettable),
              field.set(attribute, text), waitForAXValue(field, matching: { Self.normalizeAXText($0) == expected }) != nil else {
            // An ambiguous write must never be retried as an append.
            return ExecOutcome(ok: false, error: "replacement_unverified", via: "none")
        }
        return ExecOutcome(ok: true, via: attribute == kAXSelectedTextAttribute ? "ax-insert" : "ax-value",
                           postedAt: t, observed: field.summary(), planned: planned)
    }

    static func normalizeAXText(_ s: String) -> String {
        s.replacingOccurrences(of: "\r\n", with: "\n")
            .replacingOccurrences(of: "\r", with: "\n")
            .replacingOccurrences(of: "\u{00A0}", with: " ")
    }

    static func occurrenceCount(of needle: String, in haystack: String) -> Int {
        guard !needle.isEmpty else { return 0 }
        var count = 0
        var start = haystack.startIndex
        while let range = haystack.range(of: needle, range: start..<haystack.endIndex) {
            count += 1
            start = range.upperBound
        }
        return count
    }

    /// True when `after` reflects inserting `text` into `before`, allowing
    /// editor normalization (e.g. Electron/Chromium `contenteditable` reporting
    /// `"\n"` when empty and `text + "\n"` after insert, or NBSP spaces).
    static func didAXInsert(_ text: String, before: String, after: String, requireCountIncrease: Bool) -> Bool {
        let normText = normalizeAXText(text)
        guard !normText.isEmpty else { return false }
        let normBefore = normalizeAXText(before)
        let normAfter = normalizeAXText(after)
        guard normAfter != normBefore, normAfter.contains(normText) else { return false }
        if requireCountIncrease && normBefore.contains(normText) {
            return occurrenceCount(of: normText, in: normAfter) > occurrenceCount(of: normText, in: normBefore)
        }
        return true
    }

    func waitForAXInsert(_ text: String, before: String, field: AXTextField, requireCountIncrease: Bool) -> String? {
        waitForAXValue(field) { Self.didAXInsert(text, before: before, after: $0, requireCountIncrease: requireCountIncrease) }
    }

    func waitForAXValue(_ field: AXTextField, matching accept: (String) -> Bool) -> String? {
        let stepUs: useconds_t = 10_000  // 10 ms
        let timeout = mode == .drive ? max(axTypeSettleTimeout, driveSettleTimeout) : axTypeSettleTimeout
        let maxPolls = max(0, Int((timeout * 1000 / 10).rounded()))
        for attempt in 0...maxPolls {
            if let after = field.readValue(), accept(after) { return after }
            if attempt < maxPolls { axTypeSleep(stepUs) }
        }
        return nil
    }

    /// Insert text into the focused text element of the app.
    func axType(_ text: String, app: AXNode, planned: [OSEvent]) -> ExecOutcome? {
        let candidates = [app.focused, lastFocused].compactMap { $0 }.filter { $0.isText && $0.pid == app.pid }
        guard let node = candidates.first else { return nil }
        return axType(text, field: AXTextField(node), planned: planned)
    }

    func axType(_ text: String, field: AXTextField, planned: [OSEvent]) -> ExecOutcome? {
        guard !text.isEmpty else { return nil }
        if mode == .drive, field.isSecure { return ExecOutcome(ok: false, error: Self.passwordField, via: "none", planned: planned) }
        let before = field.isSecure ? "" : (field.readValue() ?? "")
        let t = clock.now()
        // 1) Replace the selection (inserts at the caret, like typing).
        if field.isSettable(kAXSelectedTextAttribute), field.set(kAXSelectedTextAttribute, text) {
            if field.isSecure {
                return ExecOutcome(ok: true, via: "ax-insert", postedAt: t, observed: field.summary(), planned: planned)
            }
            if let after = waitForAXInsert(text, before: before, field: field, requireCountIncrease: false) {
                var obs = field.summary()
                obs["value"] = after
                return ExecOutcome(ok: true, via: "ax-insert", postedAt: t, observed: obs, planned: planned)
            }
            if let out = ambiguous(field, before: before, at: t, planned: planned) { return out }
        }
        // 2) Set the whole value. Empty Chromium/Electron `contenteditable`
        // fields report `"\n"` as their empty-block sentinel; drop it so we do
        // not prepend a stray leading newline/space before the dictated text.
        let nextValue = (before == "\n" || before == "\r\n") && !text.hasPrefix("\n") ? text : before + text
        if field.isSettable(kAXValueAttribute), field.set(kAXValueAttribute, nextValue) {
            if field.isSecure {
                return ExecOutcome(ok: true, via: "ax-value", postedAt: clock.now(), observed: field.summary(), planned: planned)
            }
            if let after = waitForAXInsert(text, before: before, field: field, requireCountIncrease: true) {
                var obs = field.summary()
                obs["value"] = after
                return ExecOutcome(ok: true, via: "ax-value", postedAt: clock.now(), observed: obs, planned: planned)
            }
            if let out = ambiguous(field, before: before, at: t, planned: planned) { return out }
        }
        return nil
    }

    /// Fork, Drive: an accessibility write changed the field, but not to the text asked for. Another write
    /// would add to it, so it stops here and the brain looks. A field that still reads as before took
    /// nothing: the caller goes on to the next way.
    func ambiguous(_ field: AXTextField, before: String, at t: Double, planned: [OSEvent]) -> ExecOutcome? {
        guard mode == .drive, let after = field.readValue(), Self.normalizeAXText(after) != Self.normalizeAXText(before) else { return nil }
        return ExecOutcome(ok: false, error: Self.typeUnverified, via: "ax-insert", postedAt: t, observed: ["readback": "different"], planned: planned)
    }

    /// Return confirms and Escape cancels the focused element when it supports it.
    func axPress(_ key: String, app: AXNode, planned: [OSEvent]) -> ExecOutcome? {
        guard let f = app.focused else { return nil }
        let action: String
        switch key {
        case "return": action = kAXConfirmAction
        case "escape": action = kAXCancelAction
        default: return nil
        }
        guard f.actions.contains(action) else { return nil }
        let t = clock.now()
        guard f.perform(action) else { return nil }
        return ExecOutcome(ok: true, via: "ax-confirm", postedAt: t, observed: f.summary, planned: planned)
    }

    // MARK: - open "name"

    /// Name -> app or folder on this Mac (OpenTarget), else a running app by
    /// name or bundle id. Replaceable in tests.
    public var resolveOpen: (String) -> OpenTarget? = { name in
        let fm = FileManager.default
        let isFolder: (String) -> Bool = { p in
            var dir: ObjCBool = false
            return fm.fileExists(atPath: p, isDirectory: &dir) && dir.boolValue && !NSWorkspace.shared.isFilePackage(atPath: p)
        }
        if let t = OpenTarget.resolve(name, home: fm.homeDirectoryForCurrentUser.path, isFolder: isFolder,
                                      list: { (try? fm.contentsOfDirectory(atPath: $0)) ?? [] }) {
            return t
        }
        if !name.hasPrefix("/"), !name.hasPrefix("~"), let url = Apps.find(name)?.bundleURL { return .app(path: url.path) }
        return ApplicationNames.installed(name)
    }

    /// Opens the app (NSWorkspace) or the folder (in Finder). `activate`:
    /// bring it forward (drive); background opens without taking focus.
    /// Returns an error string or nil. Replaceable in tests.
    public lazy var performOpen: (OpenTarget, Bool) -> String? = { [unowned self] target, activate in
        let ws = NSWorkspace.shared
        let cfg = NSWorkspace.OpenConfiguration()
        cfg.activates = activate
        let done = DispatchSemaphore(value: 0)
        var failed = false
        var opened: pid_t?  // the process that took it: another copy of the same app stays where it is
        func ended(_ app: NSRunningApplication?, _ e: Error?) {
            (failed, opened) = (e != nil, app?.processIdentifier)
            done.signal()
        }
        switch target {
        case .link(let url, let browser):
            if let browser {
                ws.open([url], withApplicationAt: browser, configuration: cfg) { ended($0, $1) }
            } else {
                ws.open(url, configuration: cfg) { ended($0, $1) }
            }
        case .app(let path):
            ws.openApplication(at: URL(fileURLWithPath: path), configuration: cfg) { ended($0, $1) }
        case .folder(let path):
            // Finder, never the folder's default handler: a folder only ever shows in Finder.
            guard let finder = ws.urlForApplication(withBundleIdentifier: "com.apple.finder") else { return "open_failed" }
            ws.open([URL(fileURLWithPath: path, isDirectory: true)], withApplicationAt: finder, configuration: cfg) { ended($0, $1) }
        }
        if done.wait(timeout: .now() + 5) == .timedOut { return "open_timeout" }
        if failed { return "open_failed" }
        guard activate else { return nil }
        return Executor.answer(to: target, behind: Executor.bringForward(target, opened, stop: self.stopRequested))
    }

    /// An address or a folder is open now whatever lies over it; asked for again it would be opened twice.
    static func answer(to target: OpenTarget, behind: String?) -> String? {
        if case .app = target { return behind }
        return nil
    }

    /// The frontmost app when it can open `url` (a browser), else nil (the default handler).
    static func frontBrowser(for url: URL) -> URL? {
        guard let front = Apps.frontmost?.bundleURL?.standardizedFileURL else { return nil }
        let handlers = NSWorkspace.shared.urlsForApplications(toOpen: url).map(\.standardizedFileURL)
        return handlers.contains(front) ? front : nil
    }

    /// The app that opens `target`. A link without a browser of its own: the default app for it, so the page
    /// (or the draft of a mailto:) comes to the front instead of the app that was there.
    static func opens(_ target: OpenTarget, handler: (URL) -> URL? = { NSWorkspace.shared.urlForApplication(toOpen: $0) }) -> URL? {
        switch target {
        case .folder: return NSWorkspace.shared.urlForApplication(withBundleIdentifier: "com.apple.finder")
        case .app(let path): return URL(fileURLWithPath: path)
        case .link(let url, let browser): return browser ?? handler(url)
        }
    }

    /// Fork (carlos/drive-10x): macOS may refuse `activates` from a process that is not itself active
    /// (a menu-bar app, the headless client), so the opened app stayed behind the terminal and Drive
    /// typed into the wrong app. Ask the app itself to come forward through accessibility
    /// (AXFrontmost), the way a user's click would; best effort, the brain still checks what is in front.
    /// The app in front can still have its window under all others (WhatsApp, 24 Dec 2026): the window is raised too.
    /// Answers with the outcome's error when it stays there.
    /// One deadline for all of it: an app that does not answer lets every accessibility call wait.
    static func bringForward(_ target: OpenTarget, _ pid: pid_t?, stop: @escaping () -> Bool = { false }) -> String? {
        guard let id = opens(target).flatMap({ Bundle(url: $0)?.bundleIdentifier }) else { return nil }
        let start = uptimeNow(), end = start + 1.5
        while uptimeNow() < start + 1, !stop() {  // up to 1 s for a launching app to appear
            if let pid = pid ?? NSRunningApplication.runningApplications(withBundleIdentifier: id).first?.processIdentifier {
                if Apps.frontmost?.processIdentifier == pid { return raiseWindow(pid, until: end, stop: stop) }
                let app = AXNode.application(pid: pid)
                AXUIElementSetMessagingTimeout(app.element, 0.2)
                _ = app.set(kAXFrontmostAttribute, kCFBooleanTrue)
                if Apps.frontmost?.processIdentifier == pid { return raiseWindow(pid, until: end, stop: stop) }
            }
            Thread.sleep(forTimeInterval: 0.05)
        }
        return nil
    }

    static func uptimeNow() -> Double { ProcessInfo.processInfo.systemUptime }

    static let staysBehind = "open_failed: the app is in front, but its window stays behind the window of another app"

    static func raiseWindow(_ pid: pid_t, until end: Double, stop: @escaping () -> Bool) -> String? {
        let app = AXNode.application(pid: pid)
        AXUIElementSetMessagingTimeout(app.element, 0.2)
        return raiseWindow(until: end, goesOn: { !stop() && Apps.frontmost?.processIdentifier == pid }, covered: { DriveScope.isCovered(pid, windows: FrontScope.windowRows(), own: getpid()) }, raise: {
            guard let w = app.node(kAXFocusedWindowAttribute) ?? app.node(kAXMainWindowAttribute) else { return }
            AXUIElementSetMessagingTimeout(w.element, 0.2)
            _ = w.perform(kAXRaiseAction)
        })
    }

    /// Looks every 50 ms. An app without a window has nothing to raise. `goesOn`: no Stop, and the app is still in front.
    static func raiseWindow(until end: Double, now: () -> Double = uptimeNow, pause: () -> Void = { Thread.sleep(forTimeInterval: 0.05) },
                            goesOn: () -> Bool, covered: () -> Bool, raise: () -> Void) -> String? {
        while goesOn(), covered() {
            if now() >= end { return staysBehind }
            guard goesOn() else { return nil }
            raise()
            pause()
        }
        return nil
    }

    /// Fork: the running processes of an app bundle, e.g. a second Chrome with its own --user-data-dir.
    /// Replaceable in tests.
    var instances: (String) -> [pid_t] = { path in
        let url = URL(fileURLWithPath: path).standardizedFileURL
        let id = Bundle(url: url)?.bundleIdentifier
        return NSWorkspace.shared.runningApplications
            .filter { !$0.isTerminated && ($0.bundleURL?.standardizedFileURL == url || (id != nil && $0.bundleIdentifier == id)) }
            .map(\.processIdentifier)
    }
    /// A browser process's address field. Replaceable in tests.
    var addressBar: (pid_t) -> AddressBar = { Executor.liveAddressBar($0) }
    /// Which of several instances the task works in. Set by the session in Drive's scoped capture.
    var preferredInstance: ([pid_t]) -> pid_t? = { _ in nil }
    /// Bring one instance and its window forward; false when it did not come. Replaceable in tests.
    lazy var raiseInstance: (pid_t) -> Bool = { [unowned self] pid in
        let app = AXNode.application(pid: pid)
        AXUIElementSetMessagingTimeout(app.element, 0.5)
        return comesForward(pid) {
            NSRunningApplication(processIdentifier: pid)?.activate(options: [])
            _ = app.set(kAXFrontmostAttribute, kCFBooleanTrue)
            // It can be the app in front and still lie under another instance's window.
            if let w = app.node(kAXFocusedWindowAttribute) ?? app.node(kAXMainWindowAttribute) { _ = w.perform(kAXRaiseAction) }
            return Apps.frontmost?.processIdentifier == pid
        }
    }

    /// Replaceable in tests.
    var browserInFront: (URL) -> URL? = { Executor.frontBrowser(for: $0) }

    /// Set by the session. Missing capture identity must never select a default browser.
    public var targetBrowser: () -> URL? = { nil }
    public var defaultHandler: (URL) -> URL? = { NSWorkspace.shared.urlForApplication(toOpen: $0) }

    /// With a target app, `open` may only bring that app forward.
    func isTargetApp(_ path: String) -> Bool {
        guard let t = targetApp?.lowercased() else { return true }
        let url = URL(fileURLWithPath: path).standardizedFileURL
        if let running = Apps.find(t)?.bundleURL?.standardizedFileURL, running == url { return true }
        if url.deletingPathExtension().lastPathComponent.lowercased() == t { return true }
        return Bundle(url: url)?.bundleIdentifier?.lowercased() == t
    }

    /// `open "name"`: no input events. Dry-run resolves and reports only.
    /// Background opens without bringing anything forward; drive brings it
    /// forward. A session with a target app opens only that app. Drive
    /// reports only the opened app's display name for verification.
    func open(_ name: String) -> ExecOutcome {
        func fail(_ why: String) -> ExecOutcome { ExecOutcome(ok: false, error: why, via: "none") }
        // execute() refuses this first in Guide; kept here too so no path opens an app.
        if mode == .guide { return fail(Self.guideRefusal) }
        let target: OpenTarget
        do {
            if let url = try OpenTarget.linkURL(name) {
                var browser: URL?
                if targetApp != nil {
                    guard url.scheme?.lowercased() != "mailto", let app = targetBrowser() else {
                        return fail("off_target_app")
                    }
                    browser = app
                } else if mode == .drive, let scheme = url.scheme?.lowercased(), scheme == "http" || scheme == "https" {
                    // Fork (carlos/drive-10x): a web page opens in the browser in front (the one the task is
                    // using, Safari when the task says Safari), not always in the default browser.
                    // With no browser in front, name the default one: it is then brought forward by name.
                    browser = browserInFront(url) ?? defaultHandler(url)
                }
                target = .link(url: url, browser: browser)
            } else {
                guard let resolved = resolveOpen(name) else { return fail("open_not_found") }
                target = resolved
            }
        } catch let error as OpenTarget.LinkError {
            return fail(error.rawValue)
        } catch {
            return fail("open_invalid_url")
        }
        let kind: String
        switch target {
        case .link(let url, _):
            kind = url.scheme?.lowercased() == "mailto" ? "draft" : "url"
        case .app(let path):
            kind = "app"
            if !isTargetApp(path) { return fail("off_target_app") }
        case .folder:
            kind = "folder"
            if targetApp != nil { return fail("off_target_app") }
        }
        if mode == .dryRun {
            return ExecOutcome(ok: true, via: "dry-run", postedAt: clock.now(), observed: ["open": kind])
        }
        let t = clock.now()
        var before: [pid_t] = []
        if mode == .drive, case .app(let path) = target { before = instances(path) }
        // Fork: LaunchServices picks any instance of the app. With several, stay in the one the task works in.
        var chosen: pid_t?
        var pids: [pid_t] = []  // a web address: the browser's processes
        if mode == .drive, case .app(let path) = target {
            let pids = instances(path)
            if pids.count > 1 { chosen = preferredInstance(pids) }
        } else if mode == .drive, targetApp == nil, kind == "url", case .link(_, let browser?) = target {
            pids = instances(browser.path)
        }
        if let chosen {
            // Never fall back to the other instance: its windows are not this task's.
            guard raiseInstance(chosen) else { return fail(stopRequested() ? Self.stoppedLine : "open_failed") }
        } else if pids.count > 1, case .link(let url, _) = target {
            // macOS would pick one of them: only a copy that is known to be the task's, or none.
            guard let here = instance(of: pids) else { return fail(Self.noKnownCopy) }
            if let why = openInTab(url, pid: here) { return fail(why) }
        } else if let err = performOpen(target, mode == .drive) {
            return fail(err)
        } else if mode == .drive, let name = lostApp(target) {
            return fail("open_failed: macOS lost track of \(name) while it is running, so its windows cannot be seen or used until it is quit and opened again")
        }
        // Background opens without bringing the app forward, so nothing says
        // where the next keys go: a `press cmd+l` straight after `open
        // "Safari"` came back as no_target_app, or went to the app used before.
        // The app just opened is now the one that receives pointless commands
        // (keys, typing) until a click names another.
        if mode == .background, held.isEmpty {
            launchingPath = nil
            switch target {
            case .app(let path):
                // NSWorkspace's list of running apps catches up on the main
                // run loop, after the launch completes: an app that was not
                // running can be missing from it here. Keys then went to the
                // app in front ("open calculator and add 2 and 2" typed into
                // Finder, public benchmark). Its keys wait for it instead.
                if let pid = runningPID(path) {
                    lastPID = pid
                } else {
                    lastPID = nil
                    launchingPath = path
                }
            case .link(let url, let browser):
                // A following key must not go to the app used before the link.
                lastPID = (browser ?? defaultHandler(url)).flatMap { runningPID($0.path) }
            case .folder: break
            }
        }
        var observed = ["open": kind]
        if mode == .drive, case .app(let path) = target, let pid = chosen ?? runningPID(path) ?? instances(path).first(where: { copy(of: path, $0) }),
           let app = NSRunningApplication(processIdentifier: pid), copy(of: path, pid) {
            observed["opened_app"] = app.localizedName
            // Fork: one whose windows are all on another desktop or minimised comes back from its Dock icon. Of several copies
            // of an app, whose icon it is would not be known.
            if before == [pid], showWindow(pid, URL(fileURLWithPath: path), stopRequested) { observed["window_from"] = "dock" }
        } else if mode == .drive, case .link(let url, let browser) = target, let app = browser ?? defaultHandler(url) {
            // The brain counts this app as the task's own, so say who took the address, also a mail one.
            observed["opened_app"] = appName(app)
        }
        return ExecOutcome(ok: true, via: "workspace", postedAt: t, observed: observed)
    }

    /// Fork: the name of an app that was just opened and that macOS lists without a process (seen for a week with Safari on
    /// the MacBook, 23 Dec 2026): in front, yet every picture of it is black. Replaceable in tests.
    var lostApp: (OpenTarget) -> String? = { target in
        guard let id = Executor.opens(target).flatMap({ Bundle(url: $0)?.bundleIdentifier }) else { return nil }
        for _ in 0..<10 {  // one that macOS had put to sleep has a process again in a moment
            let apps = NSRunningApplication.runningApplications(withBundleIdentifier: id)
            if apps.isEmpty || apps.contains(where: { $0.processIdentifier > 0 }) { return nil }
            Thread.sleep(forTimeInterval: 0.1)
        }
        return NSRunningApplication.runningApplications(withBundleIdentifier: id).first?.localizedName ?? id
    }

    /// The process runs the app at `path`, not another app with the same bundle id (Xcode and its beta).
    func copy(of path: String, _ pid: pid_t) -> Bool {
        NSRunningApplication(processIdentifier: pid)?.bundleURL.map { AppIcon.sameApp($0, URL(fileURLWithPath: path)) } ?? false
    }

    /// Replaceable in tests.
    var showWindow: (pid_t, URL, () -> Bool) -> Bool = { AppIcon.showWindow($0, bundle: $1, stop: $2) }

    /// What the frames will call the app at `url`. Replaceable in tests.
    var appName: (URL) -> String = { url in
        let path = url.standardizedFileURL
        return NSWorkspace.shared.runningApplications.first { $0.bundleURL?.standardizedFileURL == path }?.localizedName
            ?? url.deletingPathExtension().lastPathComponent
    }

    // MARK: - copy X Y W H

    /// Largest picture accepted for the clipboard (a full 1280 px frame as PNG is well under this).
    public static let maxClipboardPNG = 12 * 1024 * 1024

    /// Puts PNG data on the general pasteboard. Replaceable in tests.
    public var writeClipboard: (Data) -> Bool = { png in
        guard NSImage(data: png) != nil else { return false }
        let pb = NSPasteboard.general
        pb.clearContents()
        return pb.setData(png, forType: .png)
    }

    /// `copy X Y W H`: the picture the brain sent with the command goes to the
    /// clipboard. No input events. Dry-run reports only; Guide refuses.
    public func copyPicture(_ png: Data?) -> ExecOutcome {
        func fail(_ why: String) -> ExecOutcome { ExecOutcome(ok: false, error: why, via: "none") }
        if mode == .guide { return fail(Self.guideRefusal) }
        guard let png, !png.isEmpty, png.count <= Self.maxClipboardPNG,
              png.starts(with: [0x89, 0x50, 0x4E, 0x47]) else { return fail("bad_command: copy came without a picture") }
        if mode == .dryRun {
            return ExecOutcome(ok: true, via: "dry-run", postedAt: clock.now(), observed: ["copied": "picture"])
        }
        let t = clock.now()
        guard writeClipboard(png) else { return fail("copy_failed") }
        return ExecOutcome(ok: true, via: "clipboard", postedAt: t, observed: ["copied": "picture"])
    }

    /// The running process for an app bundle path. Replaceable in tests.
    public var runningPID: (String) -> pid_t? = { path in
        let url = URL(fileURLWithPath: path).standardizedFileURL
        return NSWorkspace.shared.runningApplications.first { $0.bundleURL?.standardizedFileURL == url }?.processIdentifier
    }

    /// The app a Background `open` launched that was not in the running list
    /// yet (bundle path); nil once found, or after a click names another app.
    public private(set) var launchingPath: String?
    /// How long a key line waits for that app to appear. Replaceable in tests.
    public var launchWait: TimeInterval = 2.0

    /// `runningPID(path)`, asked again every 50 ms for up to `launchWait`.
    func waitRunning(_ path: String) -> pid_t? {
        let deadline = Date().addingTimeInterval(launchWait)
        while true {
            if let pid = runningPID(path) { return pid }
            if Date() >= deadline { return nil }
            usleep(50_000)
        }
    }

    // MARK: element commands (press #N, type #N "...", focus #N)

    /// Act on an element of an `ax.elements` table. Refuses an element that
    /// is not in the target app (`off_target_element`) and one whose role,
    /// name or frame changed since the table was sent (`stale_target`).
    /// Dry-run only re-reads it. Otherwise the AX action comes first; when the
    /// element has none, the command falls back to a click or typed keys at
    /// the element (the same path, and checks, as pixel commands).
    /// `axOnly` (the brain's fast safety path): never fall back to a click or
    /// typed keys at the element's centre when AX focus or press fails;
    /// refuse with `ax_focus_failed` instead, so the brain checks the line
    /// the normal way before it is sent again.
    public func executeElement(_ cmd: Command, node: AXNode, expected: ElementSnapshot, mapping: Mapping?,
                               axOnly: Bool = false) -> ExecOutcome {
        injected.begin()
        defer { injected.end() }
        let selection = selectedAll
        selectedAll = nil
        func fail(_ why: String, _ detail: String? = nil) -> ExecOutcome {
            ExecOutcome(ok: false, error: why, via: "none", observed: detail.map { ["detail": $0] } ?? [:])
        }
        if mode == .guide && !cmd.isGuideSafe { return fail(Self.guideRefusal) }
        let pid: pid_t
        if let name = targetApp {
            guard let p = Apps.find(name)?.processIdentifier else { return fail("no_target_app") }
            pid = p
        } else if mode == .drive, let there = Apps.frontmost?.processIdentifier, let front = there == ownPID ? there : FrontScope.shared.front() {
            // Fork (carlos/drive-10x): Drive's table is the frontmost app's; act only while that
            // app is still in front.
            pid = front
        } else {
            return fail("no_target_app")
        }
        // Fork (carlos/drive-settings-recovery-shots): an element of a helper process inside the app
        // (System Settings' panes) acts like the app's own; a table read for another app is out of date.
        let nodePid = node.pid
        let regular = nodePid == pid || NSRunningApplication(processIdentifier: nodePid)?.activationPolicy == .regular
        switch ElementOwner.check(front: pid, expected: expected, nodePid: nodePid, nodeIsRegularApp: regular) {
        case .acts: break
        case .appChanged:
            // Drive's front table: another app came forward since it was read; nothing was done. With a
            // target app the table can only be the target's: anything else stays a refusal.
            return targetApp == nil ? fail("stale_target", "another app is in front since the table") : fail("off_target_element")
        case .otherApp: return fail("off_target_element")
        }
        let now = ElementReader.snapshot(node, host: expected.host)
        if let why = ElementCheck.changed(expected, now) { return fail("stale_target", why) }
        guard let now else { return fail("stale_target", "element gone") }
        let center = now.center.map { CGPoint(x: $0.x, y: $0.y) }
        if cmd.isShow {
            // Re-read and checked like any element line; then only shown.
            var out = ExecOutcome(ok: true, via: "overlay", postedAt: clock.now(), observed: node.summary, cursor: center)
            if now.frame.count == 4 { out.area = CGRect(x: now.frame[0], y: now.frame[1], width: now.frame[2], height: now.frame[3]) }
            return out
        }
        if case .focusElement = cmd {} else if !now.enabled { return fail("element_disabled") }
        if mode == .dryRun {
            return ExecOutcome(ok: true, via: "dry-run", postedAt: clock.now(), observed: node.summary, cursor: center)
        }
        if let prompt = refusesPrompt([], node: nodePid) { return fail(SystemPrompt.code + prompt.text) }
        if !held.isEmpty && lastPID != pid {
            releaseAll()
            return fail("target_changed")
        }
        lastPID = pid
        let app = AXNode.application(pid: pid)
        let t = clock.now()

        func focus() -> Bool {
            guard node.set(kAXFocusedAttribute, kCFBooleanTrue) else { return false }
            lastFocused = node
            focusMovedAt = uptime()
            return true
        }
        // The pixel path at the element's centre, for elements without the AX action. Fork: beside a macOS prompt that
        // lies over the centre.
        func atCenter(_ c: Command) -> ExecOutcome {
            if axOnly { return Self.axFocusFailed }
            let (point, covered) = clickPoint(now.frame, centre: center)
            if let covered { return fail(SystemPrompt.covers + covered) }
            guard let p = point, let m = mapping, let shot = m.toShot(Double(p.x), Double(p.y)) else {
                return fail("no_frame_mapping")
            }
            switch c {
            case .click: return execute(.click(x: shot.x, y: shot.y, button: .left, count: 1), mapping: m)
            default: return execute(c, mapping: m)
            }
        }

        switch cmd {
        case .pressElement:
            if node.isText {
                if focus() { return ExecOutcome(ok: true, via: "ax-focus", postedAt: t, observed: node.summary, cursor: center) }
            } else if node.actions.contains(kAXPressAction) {
                let e = node.performing(kAXPressAction)
                focusMovedAt = uptime()
                if e == .success { return ExecOutcome(ok: true, via: "ax-press", postedAt: t, observed: node.summary, cursor: center) }
                // Fork: the app may have acted and only failed to say so (it was busy sending). A click on
                // top would press twice; the brain looks first.
                if mode == .drive, !Self.neverPressed.contains(e) {
                    return ExecOutcome(ok: false, error: Self.pressUnverified, via: "ax-press", postedAt: t, cursor: center)
                }
            }
            return atCenter(.click(x: 0, y: 0, button: .left, count: 1))
        case .focusElement:
            if focus() { return ExecOutcome(ok: true, via: "ax-focus", postedAt: t, observed: node.summary, cursor: center) }
            return atCenter(.click(x: 0, y: 0, button: .left, count: 1))
        case .typeElement(_, let text):
            if mode == .drive, node.isSecure { return fail(Self.passwordField) }
            if mode == .drive, case .value(let names) = SecureFieldMask.fieldNames(node.element), SecureFieldMask.namesCredential(names) {
                return fail(Self.passwordField + ": named")
            }
            if mode == .drive, offScope != nil, Self.inWebPage(node, pid: pid) {
                var out = typeIntoWebField(text, node: node, app: app, pid: pid, mapping: mapping, axOnly: axOnly, focus: focus,
                                           clickCenter: { atCenter(.click(x: 0, y: 0, button: .left, count: 1)) })
                out.cursor = center
                return out
            }
            if let selection {
                var out = replaceSelection(selection, text: text, pid: pid, requested: node, planned: [])
                if out.ok { out.cursor = center }
                return out
            }
            let before = mode == .drive && offScope != nil ? EditedField(node, pid: pid).text() : nil
            var out = typeIntoElement(text, pid: pid, mapping: mapping, focus: focus, axOnly: axOnly,
                                      axInsert: { self.axType(text, app: app, planned: []) },
                                      clickCenter: { atCenter(.click(x: 0, y: 0, button: .left, count: 1)) })
            if out.ok { out.cursor = center }
            // Set through accessibility: no keys were waited for.
            if out.ok, mode == .drive, offScope != nil, out.observed["field"] == nil { report(EditedField(node, pid: pid), before: before, &out) }
            return out
        default:
            return fail("bad_command: not an element command")
        }
    }

    /// Accessibility errors that say the press never reached the control.
    static let neverPressed: Set<AXError> = [.actionUnsupported, .notImplemented, .illegalArgument, .invalidUIElement, .apiDisabled]

    /// `type #N`: focus the field (or click it), insert the text through AX,
    /// else fall back to key events. In drive mode key events go to the
    /// system, that is to the frontmost app, and AX focus does not bring the
    /// target forward, so the fallback runs only while the target is
    /// frontmost: if it is not, the element's centre is clicked (the pixel
    /// path, with its window checks) and the target must then be frontmost,
    /// otherwise nothing is typed (`off_target_element`). Background mode
    /// posts keys to the target's pid, so it needs no such check.
    /// `axOnly`: no click at the centre; a field that refuses AX focus, or a
    /// drive-mode target that is not frontmost, refuses with `ax_focus_failed`.
    static let axFocusFailed = ExecOutcome(ok: false, error: "ax_focus_failed", via: "none",
                                           observed: ["detail": "the field refused AX focus; nothing was clicked or typed"])

    func typeIntoElement(_ text: String, pid: pid_t, mapping: Mapping?, focus: () -> Bool, axOnly: Bool = false,
                         axInsert: () -> ExecOutcome?, clickCenter: () -> ExecOutcome) -> ExecOutcome {
        var clicked = false
        if !focus() {
            if axOnly { return Self.axFocusFailed }
            let c = clickCenter()
            guard c.ok else { return c }
            clicked = true
        }
        if let out = axInsert() { return out }
        if mode == .drive && frontmostPID() != pid {
            if !clicked {
                if axOnly { return Self.axFocusFailed }
                let c = clickCenter()
                guard c.ok else { return c }
            }
            guard waitFrontmost(pid) else {
                return ExecOutcome(ok: false, error: "off_target_element", via: "none",
                                   observed: ["detail": "target app is not frontmost; keys would reach another app"])
            }
        }
        let prevPreferAX = preferAX
        preferAX = false
        defer { preferAX = prevPreferAX }
        return execute(.type(text: text), mapping: mapping)  // keys to the focused field
    }

    func waitFrontmost(_ pid: pid_t) -> Bool {
        let deadline = Date().addingTimeInterval(frontmostWait)
        while true {
            if frontmostPID() == pid { return true }
            if !(Date() < deadline) { return false }  // `<` only: see #1167
            usleep(20_000)
        }
    }

    // MARK: - Stop

    /// Release every held key and button. Returns the names released
    /// (for `computer.input.nack.released`).
    @discardableResult
    public func releaseAll() -> [String] {
        selectedAll = nil
        let names = held.names
        guard !names.isEmpty else { return [] }
        // Esc twice, a takeover, a closed connection or a crash: the button
        // goes back to where it went down before it is let go.
        let evs = EventPlanner.releaseAll(&held, at: pressedAt.map { (x: Double($0.x), y: Double($0.y)) })
        pressedAt = nil
        switch mode {
        case .dryRun, .guide: break
        case .drive:
            // Private Drive posted keys to the shared app: release them there.
            let keys: PostTarget = keyPID.map { .process($0) } ?? .system
            for e in evs { try? poster.post(e, to: Self.isKey(e) ? keys : .system) }
        case .background:
            if let pid = lastPID { for e in evs { try? poster.post(e, to: .process(pid)) } }
        }
        return names
    }
}
