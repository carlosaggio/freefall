import AppKit
import ApplicationServices

/// Fork (23 Dec 2026): `open` brought an app forward and there was still nothing of it to see, so Drive asked the user to
/// show the window. Two cases, both solved the way a person does it, by pressing the app's icon:
/// - its windows are on another desktop, or minimised: its Dock icon goes there or brings them back;
/// - it lives in the menu bar: its icon at the top right opens its window.
enum AppIcon {
    enum Place: String { case dock, menuBar = "menu_bar" }

    static func showWindow(_ pid: pid_t, bundle: String) -> Place? {
        showWindow(wait: 0.6, visible: { hasWindow(pid, onScreen: true) }, elsewhere: { hasWindow(pid, onScreen: false) },
                   dock: { dockIcon(bundle) }, menuBar: { menuBarIcons(pid) }, press: press)
    }

    static func showWindow(wait: TimeInterval, visible: () -> Bool, elsewhere: () -> Bool, dock: () -> AXNode?,
                           menuBar: () -> [AXNode], press: (AXNode) -> Void) -> Place? {
        // Opening may bring a window by itself; a press then would close or cover it.
        func shows(within seconds: TimeInterval) -> Bool {
            let end = Date().addingTimeInterval(seconds)
            repeat {
                if visible() { return true }
                usleep(50_000)
            } while Date() < end
            return false
        }
        if shows(within: wait) { return nil }
        if elsewhere(), let icon = dock(), !visible() {
            press(icon)
            if shows(within: wait * 3) { return .dock }  // a change of desktop is animated
        }
        let icons = menuBar()
        guard icons.count == 1, !visible() else { return nil }  // of several, which one is not known
        press(icons[0])
        return .menuBar
    }

    static func hasWindow(_ pid: pid_t, onScreen: Bool) -> Bool {
        let which: CGWindowListOption = onScreen ? [.optionOnScreenOnly, .excludeDesktopElements] : [.optionAll, .excludeDesktopElements]
        let rows = CGWindowListCopyWindowInfo(which, kCGNullWindowID) as? [[String: Any]] ?? []
        return rows.contains { row in
            guard (row[kCGWindowOwnerPID as String] as? pid_t) == pid else { return false }
            let box = (row[kCGWindowBounds as String] as? NSDictionary).flatMap { CGRect(dictionaryRepresentation: $0) } ?? .zero
            let layer = row[kCGWindowLayer as String] as? Int ?? 0
            return isWindow(layer: layer, alpha: row[kCGWindowAlpha as String] as? Double ?? 1, box: box) && (onScreen || layer == 0)
        }
    }

    /// A window, panel, popover or open menu; not a menu bar icon (as low as the menu bar) or an invisible helper.
    static func isWindow(layer: Int, alpha: Double, box: CGRect) -> Bool {
        layer >= 0 && alpha > 0 && box.width >= 40 && box.height >= 45
    }

    static func dockIcon(_ bundle: String) -> AXNode? {
        guard let dock = NSRunningApplication.runningApplications(withBundleIdentifier: "com.apple.dock").first else { return nil }
        let app = AXNode.application(pid: dock.processIdentifier)
        AXUIElementSetMessagingTimeout(app.element, 0.3)
        let wanted = URL(fileURLWithPath: bundle).standardizedFileURL.path
        return app.children.flatMap(\.children).first { item in
            (item.attr(kAXURLAttribute) as? URL)?.standardizedFileURL.path == wanted
        }
    }

    static func menuBarIcons(_ pid: pid_t) -> [AXNode] {
        let app = AXNode.application(pid: pid)
        AXUIElementSetMessagingTimeout(app.element, 0.3)
        return app.node("AXExtrasMenuBar")?.children ?? []
    }

    /// An icon that opens a menu answers only once the menu closes: do not wait for it.
    static func press(_ icon: AXNode) {
        AXUIElementSetMessagingTimeout(icon.element, 0.3)
        AXUIElementPerformAction(icon.element, kAXPressAction as CFString)
    }
}
