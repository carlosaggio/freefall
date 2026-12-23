import AppKit
import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

/// Fork: live run 23 Dec 2026, `open "Skydive"` showed nothing, because its window opens from its menu bar icon only.
@Suite struct MenuBarIconTests {
    private let node = AXNode.application(pid: 1)

    private func opens(windows: [Bool], icons: Int) -> (Bool, Int) {
        var looks = 0, presses = 0
        let done = MenuBarIcon.openIfWindowless(7, wait: 0.12, hasWindow: { _ in looks += 1; return windows[min(looks, windows.count) - 1] },
                                                icons: { _ in Array(repeating: node, count: icons) }, press: { _ in presses += 1 })
        return (done, presses)
    }

    @Test func anAppWithNoWindowIsOpenedFromItsOneIcon() {
        #expect(opens(windows: [false], icons: 1) == (true, 1))
        #expect(opens(windows: [true], icons: 1) == (false, 0))
        #expect(opens(windows: [false, true], icons: 1) == (false, 0))  // its window came back by itself: a press would close it
        #expect(opens(windows: [false], icons: 0) == (false, 0))
        #expect(opens(windows: [false], icons: 2) == (false, 0))  // which one is not known
    }

    @Test func theIconItselfIsNoWindow() {
        #expect(!MenuBarIcon.isWindow(layer: 25, alpha: 1, box: CGRect(x: 1200, y: 0, width: 60, height: 37)))
        #expect(MenuBarIcon.isWindow(layer: 25, alpha: 1, box: CGRect(x: 1200, y: 40, width: 320, height: 200)))
        #expect(MenuBarIcon.isWindow(layer: 0, alpha: 1, box: CGRect(x: 0, y: 40, width: 600, height: 400)))
        #expect(!MenuBarIcon.isWindow(layer: 0, alpha: 0, box: CGRect(x: 0, y: 40, width: 600, height: 400)))
    }

    @Test func onlyAnAppThatWasRunningHasItsIconPressed() throws {
        let path = "/System/Library/CoreServices/Finder.app"  // always running, so its name is known
        let finder = try #require(NSRunningApplication.runningApplications(withBundleIdentifier: "com.apple.finder").first).processIdentifier
        for (running, mode, expected) in [(true, InputMode.drive, 1), (false, .drive, 0), (true, .background, 0), (true, .dryRun, 0)] {
            let e = Executor(mode: mode)
            var presses = 0, opened = false
            e.resolveOpen = { _ in .app(path: path) }
            e.performOpen = { _, _ in opened = true; return nil }
            e.runningPID = { _ in running || opened ? finder : nil }
            e.pressMenuBarIcon = { _ in presses += 1; return true }
            let out = e.execute(.open(target: "Finder"), mapping: nil)
            #expect(out.ok && presses == expected && (out.observed["menu_bar_icon"] == "pressed") == (expected == 1))
        }
    }
}
