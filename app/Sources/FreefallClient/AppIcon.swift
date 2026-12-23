import AppKit
import ApplicationServices

/// Fork (23 Dec 2026): `open` brought an app forward whose windows are all on another desktop or minimised, so there was
/// nothing of it to see. Its Dock icon goes to that desktop, or brings the window back, as it does for a person.
enum AppIcon {
    static func showWindow(_ pid: pid_t, bundle: URL, stop: () -> Bool) -> Bool {
        guard pid != getpid() else { return false }
        return showWindow(stop: stop, visible: { hasWindow(pid, onScreen: true) }, elsewhere: { hasWindow(pid, onScreen: false) },
                          icon: { dockIcon(bundle) }, press: press)
    }

    /// True once a window shows that did not before. `settle`: opening may bring one by itself, and a press on the icon of an
    /// app that shows its window can hide it.
    static func showWindow(settle: TimeInterval = 0.6, appear: TimeInterval = 1.2, stop: () -> Bool, visible: () -> Bool,
                           elsewhere: () -> Bool, icon: () -> AXNode?, press: (AXNode) -> Void) -> Bool {
        func shows(within seconds: TimeInterval) -> Bool {
            let end = Date().addingTimeInterval(seconds)
            repeat {
                if visible() { return true }
                usleep(50_000)
            } while Date() < end && !stop()
            return false
        }
        if visible() || !elsewhere() || shows(within: settle) { return false }
        guard let icon = icon(), !visible(), !stop() else { return false }
        press(icon)
        return shows(within: appear)
    }

    static func hasWindow(_ pid: pid_t, onScreen: Bool) -> Bool {
        let which: CGWindowListOption = onScreen ? [.optionOnScreenOnly, .excludeDesktopElements] : [.optionAll, .excludeDesktopElements]
        let rows = CGWindowListCopyWindowInfo(which, kCGNullWindowID) as? [[String: Any]] ?? []
        return rows.contains { row in
            guard (row[kCGWindowOwnerPID as String] as? pid_t) == pid else { return false }
            let box = (row[kCGWindowBounds as String] as? NSDictionary).flatMap { CGRect(dictionaryRepresentation: $0) } ?? .zero
            return isWindow(layer: row[kCGWindowLayer as String] as? Int ?? 0, alpha: row[kCGWindowAlpha as String] as? Double ?? 1, box: box,
                            title: row[kCGWindowName as String] as? String ?? "", onScreen: onScreen)
        }
    }

    /// On screen: any window or panel. Off it, only what looks like one of the user's: many apps keep hidden helpers without a title.
    static func isWindow(layer: Int, alpha: Double, box: CGRect, title: String, onScreen: Bool) -> Bool {
        guard layer >= 0, alpha > 0 else { return false }
        return onScreen ? box.width >= 40 && box.height >= 45 : layer == 0 && !title.isEmpty && box.width >= 100 && box.height >= 100
    }

    static func dockIcon(_ bundle: URL) -> AXNode? {
        guard let dock = NSRunningApplication.runningApplications(withBundleIdentifier: "com.apple.dock").first else { return nil }
        let app = AXNode.application(pid: dock.processIdentifier)
        AXUIElementSetMessagingTimeout(app.element, 0.3)
        let items = app.children.flatMap(\.children).compactMap { n in (n.attr(kAXURLAttribute) as? URL).map { (n, $0) } }
        return pick(items, bundle)
    }

    /// The one icon of that app. Safari's is at /System/Volumes/Preboot/Cryptexes/... while it is opened as /Applications/Safari.app.
    static func pick<T>(_ items: [(T, URL)], _ bundle: URL) -> T? {
        let found = items.filter { sameApp($0.1, bundle) }
        return found.count == 1 ? found[0].0 : nil
    }

    static func sameApp(_ a: URL, _ b: URL) -> Bool {
        // Bundle knows where macOS really keeps it; the bundle id alone would take a beta for the release.
        func place(_ u: URL) -> String { (Bundle(url: u)?.bundleURL ?? u).resolvingSymlinksInPath().standardizedFileURL.path }
        return a.standardizedFileURL.path == b.standardizedFileURL.path || place(a) == place(b)
    }

    static func press(_ icon: AXNode) {
        AXUIElementSetMessagingTimeout(icon.element, 0.3)
        AXUIElementPerformAction(icon.element, kAXPressAction as CFString)
    }
}
