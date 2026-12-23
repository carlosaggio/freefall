import AppKit
import ApplicationServices

/// Fork (23 Dec 2026): an app that lives in the menu bar shows no window when it is opened, only when its icon at the
/// top right is pressed. `open "Skydive"` then left Drive with nothing to see, and it asked the user to click the icon.
enum MenuBarIcon {
    /// Presses the app's own icon when the app is running, shows no window, and has exactly one icon.
    static func openIfWindowless(_ pid: pid_t) -> Bool {
        openIfWindowless(pid, wait: 0.6, hasWindow: hasWindow, icons: icons, press: press)
    }

    static func openIfWindowless(_ pid: pid_t, wait: TimeInterval, hasWindow: (pid_t) -> Bool, icons: (pid_t) -> [AXNode],
                                 press: (AXNode) -> Void) -> Bool {
        // Opening may bring a window back by itself (a closed document window, a minimised one).
        let end = Date().addingTimeInterval(wait)
        repeat {
            if hasWindow(pid) { return false }
            usleep(50_000)
        } while Date() < end
        let found = icons(pid)
        guard found.count == 1, !hasWindow(pid) else { return false }
        press(found[0])
        return true
    }

    static func hasWindow(_ pid: pid_t) -> Bool {
        let rows = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] ?? []
        return rows.contains { row in
            guard (row[kCGWindowOwnerPID as String] as? pid_t) == pid else { return false }
            let box = (row[kCGWindowBounds as String] as? NSDictionary).flatMap { CGRect(dictionaryRepresentation: $0) } ?? .zero
            return isWindow(layer: row[kCGWindowLayer as String] as? Int ?? 0, alpha: row[kCGWindowAlpha as String] as? Double ?? 1, box: box)
        }
    }

    /// A window, panel, popover or open menu; not the icon itself (as low as the menu bar) or an invisible helper.
    static func isWindow(layer: Int, alpha: Double, box: CGRect) -> Bool {
        layer >= 0 && alpha > 0 && box.width >= 40 && box.height >= 45
    }

    static func icons(_ pid: pid_t) -> [AXNode] {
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
