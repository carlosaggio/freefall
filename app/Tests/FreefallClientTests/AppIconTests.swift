import AppKit
import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

/// Fork: live runs 23 Dec 2026, `open` of an app whose window was not on this desktop showed nothing.
@Suite struct AppIconTests {
    private static let finder = "/System/Library/CoreServices/Finder.app"  // always running, so its name is known

    /// `after`: the presses after which a window shows (nil: never). `late`: it comes by itself at this look.
    private func run(after: Int?, elsewhere: Bool = true, inDock: Bool = true, late: Int? = nil, stopAt: Int? = nil) -> (Bool, Int) {
        var pressed = 0, looks = 0, asked = 0
        let shown = AppIcon.showWindow(settle: 0.15, appear: 0.15, stop: { asked += 1; return stopAt.map { asked >= $0 } ?? false },
                                       visible: { looks += 1; return after.map { pressed >= $0 } ?? false || late.map { looks >= $0 } ?? false },
                                       elsewhere: { elsewhere }, icon: { inDock ? AXNode.application(pid: 1) : nil }, press: { _ in pressed += 1 })
        return (shown, pressed)
    }

    @Test func aWindowElsewhereComesFromTheDock() {
        #expect(run(after: 1) == (true, 1))
        #expect(run(after: nil) == (false, 1))
        #expect(run(after: 0) == (false, 0))
        #expect(run(after: 1, elsewhere: false) == (false, 0))
        #expect(run(after: 1, inDock: false) == (false, 0))
        #expect(run(after: nil, late: 3) == (false, 0))  // it came by itself: a press could hide it
        #expect(run(after: 1, stopAt: 1) == (false, 0))
    }

    @Test func aHiddenHelperIsNoWindowElsewhere() {
        let box = CGRect(x: 0, y: 33, width: 1481, height: 902)
        func off(_ title: String, _ layer: Int = 0, _ box: CGRect) -> Bool { AppIcon.isWindow(layer: layer, alpha: 1, box: box, title: title, onScreen: false) }
        #expect(off("Test shop", 0, box) && !off("", 0, box) && !off("Panel", 25, box))
        #expect(!off("Small", 0, CGRect(x: 0, y: 482, width: 54, height: 54)))
        #expect(AppIcon.isWindow(layer: 0, alpha: 1, box: box, title: "", onScreen: true) && !AppIcon.isWindow(layer: 0, alpha: 0, box: box, title: "", onScreen: true))
    }

    @Test func theIconOfTheAppIsPickedWhereverItIsInstalled() throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        let real = URL(fileURLWithPath: Self.finder), link = folder.appendingPathComponent("Finder.app")
        try FileManager.default.createSymbolicLink(at: link, withDestinationURL: real)
        let mail = URL(fileURLWithPath: "/System/Applications/Mail.app")
        #expect(AppIcon.pick([(1, mail), (2, real)], link) == 2)
        #expect(AppIcon.pick([(1, mail), (2, folder)], link) == nil)
        #expect(AppIcon.pick([(1, real), (2, real)], link) == nil)
        let beta = folder.appendingPathComponent("Finder-beta.app/Contents")  // the same bundle id somewhere else
        try FileManager.default.createDirectory(at: beta, withIntermediateDirectories: true)
        try FileManager.default.copyItem(at: real.appendingPathComponent("Contents/Info.plist"), to: beta.appendingPathComponent("Info.plist"))
        #expect(!AppIcon.sameApp(real, beta.deletingLastPathComponent()))
        // Safari as it is opened and as it runs.
        let safari = URL(fileURLWithPath: "/Applications/Safari.app"), runs = URL(fileURLWithPath: "/System/Volumes/Preboot/Cryptexes/App/System/Applications/Safari.app")
        if FileManager.default.fileExists(atPath: runs.path) { #expect(AppIcon.sameApp(safari, runs)) }
    }

    @Test func onlyTheOneCopyThatWasRunningIsLookedFor() throws {
        let finder = try #require(NSRunningApplication.runningApplications(withBundleIdentifier: "com.apple.finder").first).processIdentifier
        for (copies, mode, expected) in [([finder], InputMode.drive, 1), ([], .drive, 0), ([finder, 1], .drive, 0), ([finder], .background, 0), ([finder], .dryRun, 0)] {
            let e = Executor(mode: mode)
            var looks = 0, opened = false
            e.resolveOpen = { _ in .app(path: Self.finder) }
            e.performOpen = { _, _ in opened = true; return nil }
            e.instances = { _ in opened && copies.isEmpty ? [finder] : copies }
            e.preferredInstance = { _ in finder }
            e.raiseInstance = { _ in true }
            e.runningPID = { _ in nil }  // Safari: its path is not the one it was opened by
            e.showWindow = { _, _, _ in looks += 1; return true }
            let out = e.execute(.open(target: "Finder"), mapping: nil)
            #expect(out.ok && looks == expected && (out.observed["window_from"] == "dock") == (expected == 1))
            #expect(mode != .drive || out.observed["opened_app"] != nil)
        }
    }

    @Test func freefallNeverPressesItsOwnIcon() {
        #expect(!AppIcon.showWindow(getpid(), bundle: URL(fileURLWithPath: Self.finder), stop: { false }))
    }

    @Test func anAppMacOSLostTrackOfIsSaidAtOnce() {
        for (mode, lost) in [(InputMode.drive, true), (.drive, false), (.background, true)] {
            let e = Executor(mode: mode)
            e.resolveOpen = { _ in .app(path: Self.finder) }
            e.instances = { _ in [] }
            e.performOpen = { _, _ in nil }
            e.lostApp = { _ in lost ? "Finder" : nil }
            let out = e.execute(.open(target: "Finder"), mapping: nil)
            #expect(out.ok == !(mode == .drive && lost) && (out.error?.hasPrefix("open_failed: macOS lost track of Finder") ?? false) == !out.ok)
        }
        #expect(Executor(mode: .drive).lostApp(.app(path: Self.finder)) == nil)
        #expect(Executor(mode: .drive).lostApp(.app(path: "/System/Applications/Chess.app")) == nil)  // not running: not lost
    }

    /// WhatsApp, 24 Dec 2026: active, with its window under five others.
    @Test func openRaisesTheWindowOrSaysThatItStaysBehind() {
        var raised = 0
        var clock = 0.0, front = true
        func raise(_ covered: @escaping () -> Bool, _ takes: Double = 0.1) -> String? {
            (raised, clock) = (0, 0)
            return Executor.raiseWindow(until: 1.5, now: { clock }, pause: { clock += 0.05 }, goesOn: { front }, covered: covered, raise: { raised += 1; clock += takes })
        }
        #expect(raise { raised < 2 } == nil && raised == 2)
        #expect(raise { false } == nil && raised == 0)
        #expect(raise { true } == Executor.staysBehind && clock >= 1.5 && clock < 1.7)
        // An app that does not answer: each try waits, the whole does not.
        #expect(raise({ true }, 0.6) == Executor.staysBehind && raised <= 3 && clock < 2.2)
        // Stop, or another app came to the front: no window is raised any more, and nothing is said about this one.
        #expect(raise { if raised == 1 { front = false }; return true } == nil && raised == 1)
        front = false
        #expect(raise { true } == nil && raised == 0)
    }

    /// Asked for again it would be opened twice.
    @Test func anAddressIsNeverReportedAsFailedBecauseItLiesBehind() {
        let url = URL(string: "https://example.com")!
        for t in [OpenTarget.link(url: url, browser: nil), .link(url: url, browser: URL(fileURLWithPath: Self.finder)), .folder(path: "/tmp")] {
            #expect(Executor.answer(to: t, behind: Executor.staysBehind) == nil)
        }
        #expect(Executor.answer(to: .app(path: Self.finder), behind: Executor.staysBehind) == Executor.staysBehind)
        #expect(Executor.answer(to: .app(path: Self.finder), behind: nil) == nil)
    }
}
