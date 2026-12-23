import AppKit
import FreefallCore

/// Reads what `DriveScope` decides on: the window list, the app in front and its focused window.
/// Called from the capture queue, the input queue and the accessibility queue; every read is bounded.
public final class FrontScope: @unchecked Sendable {
    public static let shared = FrontScope()

    private let lock = NSLock()
    private var lastFront: pid_t?
    /// Apps that were in front, newest first. Two instances of one app differ only by this.
    private var recent: [pid_t] = []
    /// The process this task works in, for each app it used (by bundle id). nil: no task runs.
    private var task: [String: pid_t]?
    private var menus: (pid: pid_t, at: Double, width: Double?)?
    let own = ProcessInfo.processInfo.processIdentifier

    /// Replaceable in tests.
    var frontmost: () -> pid_t? = { Apps.frontmost?.processIdentifier }
    var rows: () -> [ScopeWindow] = { FrontScope.windowRows() }
    var focus: (pid_t) -> ScopeFocus? = { FrontScope.focusedWindow(pid: $0) }
    var isBrowser: (pid_t) -> Bool = {
        NSRunningApplication(processIdentifier: $0)?.bundleIdentifier.map(DriveScope.browsers.contains) ?? false
    }

    var bundleID: (pid_t) -> String? = { NSRunningApplication(processIdentifier: $0)?.bundleIdentifier }
    /// A macOS prompt owner, by its own name.
    var isPrompt: (pid_t) -> Bool = {
        let app = NSRunningApplication(processIdentifier: $0)
        return [app?.localizedName, app?.executableURL?.lastPathComponent].contains { $0.map(DriveScope.systemPrompts.contains) ?? false }
    }
    var isAlive: (pid_t) -> Bool = { NSRunningApplication(processIdentifier: $0).map { !$0.isTerminated } ?? false }

    /// A task starts: the app in front is its own.
    func newTask() {
        lock.withLock { task = [:] }
        used()
    }
    func endTask() { lock.withLock { task = nil } }

    /// A line of the task ran: the process now in front is the one it works in, unless it has one of that app already.
    func used() {
        guard let pid = front(), pid != own, let id = bundleID(pid) else { return }
        let had = lock.withLock { task?[id] }
        if had == nil || !isAlive(had!) { lock.withLock { task?[id] = pid } }
    }

    /// Another running copy of an app the task works in: its windows are somebody else's, never shown or typed into.
    func strange(_ pid: pid_t) -> Bool {
        guard let mine = lock.withLock({ task }), !mine.isEmpty, let id = bundleID(pid), let its = mine[id], its != pid else { return false }
        return isAlive(its)
    }

    /// The app Drive works in: the one in front, or, while Freefall itself is (its popover is open), the
    /// last one that was. A macOS prompt in front lies over the app that is worked in. nil: not known yet.
    public func front() -> pid_t? {
        var now = frontmost()
        if now.map(isPrompt) ?? true { now = DriveScope.worked(front: now, windows: rows(), own: own) }
        lock.lock(); defer { lock.unlock() }
        if let now, now != own {
            lastFront = now
            if recent.first != now { recent = Array(([now] + recent.filter { $0 != now }).prefix(32)) }
        }
        guard let pid = lastFront, now != nil else { return now == own ? nil : now }
        return pid
    }

    /// Of several running instances of one app, the one the task works in: in front now, or last. nil: none was.
    func latest(of pids: [pid_t]) -> pid_t? {
        _ = front()
        lock.lock(); defer { lock.unlock() }
        return task?.values.first { pids.contains($0) } ?? recent.first { pids.contains($0) }
    }

    /// The plan for this moment, with the windows it was made from.
    public func plan() -> (plan: DrivePlan, windows: [ScopeWindow]) {
        let there = front()
        let pid = there.flatMap { strange($0) ? nil : $0 }
        // Accessibility first, the window list after: a window that closed in between is simply not there.
        let f = pid.flatMap(focus)
        let windows = rows()
        let p = DriveScope.plan(windows: windows, front: pid, own: own, focus: f, isBrowser: pid.map(isBrowser) ?? false,
                                menuWidth: pid.flatMap(menuWidth))
        // The app in front changed while this was read: the answer would mix two apps. Show nothing this time.
        guard front() == there else {
            var none = DrivePlan()
            none.onScreen = p.onScreen
            return (none, windows)
        }
        return (p, windows)
    }

    /// The part of the menu bar the app's own menus take; status items of other apps are to the right.
    private func menuWidth(_ pid: pid_t) -> Double? {
        let now = ProcessInfo.processInfo.systemUptime
        lock.lock()
        if let m = menus, m.pid == pid, now - m.at < 2 {
            lock.unlock()
            return m.width
        }
        lock.unlock()
        let app = AXNode.application(pid: pid)
        AXUIElementSetMessagingTimeout(app.element, 0.2)
        let right = app.node(kAXMenuBarAttribute)?.children.compactMap(\.frame).map { Double($0.maxX) }.max()
        let left = app.node(kAXMenuBarAttribute)?.frame.map { Double($0.minX) } ?? 0
        let width = right.map { $0 - left }.flatMap { $0 > 0 ? $0 : nil }
        lock.lock()
        menus = (pid, now, width)
        lock.unlock()
        return width
    }

    static func focusedWindow(pid: pid_t) -> ScopeFocus? {
        let app = AXNode.application(pid: pid)
        AXUIElementSetMessagingTimeout(app.element, 0.2)
        guard let w = app.node(kAXFocusedWindowAttribute) ?? app.node(kAXMainWindowAttribute), let f = w.frame else { return nil }
        return ScopeFocus(x: Double(f.minX), y: Double(f.minY), w: Double(f.width), h: Double(f.height), title: w.title)
    }

    /// Every on-screen window, front to back.
    static func windowRows() -> [ScopeWindow] {
        guard let info = CGWindowListCopyWindowInfo([.optionOnScreenOnly], kCGNullWindowID) as? [[String: Any]] else { return [] }
        return info.compactMap { w in
            guard let n = (w[kCGWindowNumber as String] as? NSNumber)?.intValue,
                  let pid = (w[kCGWindowOwnerPID as String] as? NSNumber)?.int32Value,
                  let b = w[kCGWindowBounds as String] as? NSDictionary, let r = CGRect(dictionaryRepresentation: b as CFDictionary)
            else { return nil }
            return ScopeWindow(number: n, pid: pid, layer: (w[kCGWindowLayer as String] as? NSNumber)?.intValue ?? 0,
                               x: Double(r.minX), y: Double(r.minY), w: Double(r.width), h: Double(r.height),
                               alpha: (w[kCGWindowAlpha as String] as? NSNumber)?.doubleValue ?? 1,
                               title: w[kCGWindowName as String] as? String ?? "",
                               owner: w[kCGWindowOwnerName as String] as? String ?? "")
        }
    }

    /// Where a click or scroll would land now, against the picture it was planned on.
    /// The first point that is not on a shown window, or nil when all are.
    func offScope(_ planned: [OSEvent], seen: Set<Int>?, pointer: (x: Double, y: Double)) -> Bool {
        let (plan, windows) = plan()
        let mine = OwnWindows.snapshot()
        var stack = mine.takingClicks.map {
            StackedWindow(x: Double($0.minX), y: Double($0.minY), w: Double($0.width), h: Double($0.height), isTarget: false, owner: "Freefall")
        }
        stack += DriveScope.stack(windows: windows, plan: plan, seen: seen, through: mine.clickThrough)
        if CaptureSource.offTarget(planned, stack: stack, pointer: pointer) != nil { return true }
        // The Dock's window covers the display, so only a hit test tells whether its bar is under the point.
        guard let dock = windows.first(where: { $0.owner == "Dock" })?.pid else { return false }
        return planned.contains { e in
            guard e.kind == .mouseDown || e.kind == .scroll, let x = e.x, let y = e.y else { return false }
            return Apps.pidAt(CGPoint(x: x, y: y), excluding: [own]) == dock
        }
    }
}
