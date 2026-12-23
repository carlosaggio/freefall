import AppKit
import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

/// Fork: live runs 23 Dec 2026. `open "Skydive"` showed nothing (its window opens from its menu bar icon only), and
/// `open "Safari"` showed nothing (its window was on the other desktop).
@Suite struct AppIconTests {
    private let dock = AXNode.application(pid: 1), bar = AXNode.application(pid: 2)

    /// `after`: the presses after which a window shows (0: at once; nil: never).
    private func run(after: Int?, elsewhere: Bool, inDock: Bool = true, icons: Int = 0) -> (AppIcon.Place?, [String]) {
        var pressed: [String] = []
        let place = AppIcon.showWindow(wait: 0.06, visible: { after.map { pressed.count >= $0 } ?? false }, elsewhere: { elsewhere },
                                       dock: { inDock ? dock : nil }, menuBar: { Array(repeating: bar, count: icons) },
                                       press: { pressed.append(CFEqual($0.element, dock.element) ? "dock" : "bar") })
        return (place, pressed)
    }

    @Test func aWindowOnAnotherDesktopComesFromTheDock() {
        #expect(run(after: 0, elsewhere: true, icons: 1) == (nil, []))
        #expect(run(after: 1, elsewhere: true, icons: 1) == (.dock, ["dock"]))
        #expect(run(after: 2, elsewhere: true, icons: 1) == (.menuBar, ["dock", "bar"]))
        #expect(run(after: nil, elsewhere: true) == (nil, ["dock"]))
    }

    @Test func anAppInTheMenuBarOpensFromItsOneIcon() {
        #expect(run(after: 1, elsewhere: false, icons: 1) == (.menuBar, ["bar"]))
        #expect(run(after: 1, elsewhere: true, inDock: false, icons: 1) == (.menuBar, ["bar"]))
        #expect(run(after: nil, elsewhere: false, icons: 2) == (nil, []))
        #expect(run(after: nil, elsewhere: false) == (nil, []))
    }

    @Test func theIconItselfIsNoWindow() {
        #expect(!AppIcon.isWindow(layer: 25, alpha: 1, box: CGRect(x: 1200, y: 0, width: 60, height: 37)))
        #expect(AppIcon.isWindow(layer: 25, alpha: 1, box: CGRect(x: 1200, y: 40, width: 320, height: 200)))
        #expect(!AppIcon.isWindow(layer: 0, alpha: 0, box: CGRect(x: 0, y: 40, width: 600, height: 400)))
    }

    @Test func onlyAnAppThatWasRunningIsLookedFor() throws {
        let path = "/System/Library/CoreServices/Finder.app"  // always running, so its name is known
        let finder = try #require(NSRunningApplication.runningApplications(withBundleIdentifier: "com.apple.finder").first).processIdentifier
        for (running, mode, expected) in [(true, InputMode.drive, 1), (false, .drive, 0), (true, .background, 0), (true, .dryRun, 0)] {
            let e = Executor(mode: mode)
            var looks = 0, opened = false
            e.resolveOpen = { _ in .app(path: path) }
            e.performOpen = { _, _ in opened = true; return nil }
            e.runningPID = { _ in running || opened ? finder : nil }
            e.showWindow = { _, _ in looks += 1; return .dock }
            let out = e.execute(.open(target: "Finder"), mapping: nil)
            #expect(out.ok && looks == expected && (out.observed["window_from"] == "dock") == (expected == 1))
        }
    }

    @Test func anAppMacOSLostTrackOfIsSaidAtOnce() {
        for (mode, lost) in [(InputMode.drive, true), (.drive, false), (.background, true)] {
            let e = Executor(mode: mode)
            e.resolveOpen = { _ in .app(path: "/System/Library/CoreServices/Finder.app") }
            e.performOpen = { _, _ in nil }
            e.showWindow = { _, _ in nil }
            e.lostApp = { _ in lost ? "Finder" : nil }
            let out = e.execute(.open(target: "Finder"), mapping: nil)
            #expect(out.ok == !(mode == .drive && lost) && (out.error?.hasPrefix("open_failed: macOS lost track of Finder") ?? false) == !out.ok)
        }
        #expect(Executor(mode: .drive).lostApp(.app(path: "/System/Library/CoreServices/Finder.app")) == nil)
    }
}
