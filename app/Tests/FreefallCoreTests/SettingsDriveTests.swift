import Foundation
import Testing
@testable import FreefallCore

/// Fork (carlos/drive-settings-recovery-shots). Live (Mac mini, 22 Dec 2026, build e3ef421): in System
/// Settings the planner got lost searching for "Desktop & Dock", then `press #7` on the Dock switch
/// failed and the task stopped. Three client rules behind the fix.
@Suite struct SettingsDriveTests {
    // ------------------------------------------------------------ open a pane by URL
    @Test func settingsPaneURLsOpen() throws {
        for text in ["x-apple.systempreferences:com.apple.Desktop-Settings.extension",
                     "x-apple.systempreferences:com.apple.settings.PrivacySecurity.extension?Privacy_Accessibility"] {
            let url = try #require(try OpenTarget.linkURL(text))
            #expect(url.scheme == "x-apple.systempreferences")
        }
    }

    @Test func nothingElseUnderThatSchemeOpens() {
        for text in ["x-apple.systempreferences:", "x-apple.systempreferences:com.apple.x?a=b",
                     "x-apple.systempreferences://evil.example.com/x", "x-apple.systempreferences:com.apple.x/../y",
                     "x-apple.systempreferences:com.apple.x\n", "x-apple.systempreferences:" + String(repeating: "a", count: 101)] {
            #expect(throws: OpenTarget.LinkError.invalid) { try OpenTarget.linkURL(text) }
        }
        #expect(throws: OpenTarget.LinkError.scheme) { try OpenTarget.linkURL("x-apple.other:com.apple.x") }
        #expect(throws: OpenTarget.LinkError.scheme) { try OpenTarget.linkURL("file:///etc/passwd") }
    }

    // ------------------------------------------------------------ elements of a pane's helper process
    func snap(pid: Int32, host: Int32? = nil) -> ElementSnapshot {
        ElementSnapshot(role: "AXCheckBox", name: "Automatically hide and show the Dock", frame: [0, 0, 20, 10],
                        enabled: true, pid: pid, host: host)
    }

    @Test func aPaneSwitchInAHelperProcessActs() {
        // System Settings is pid 100; its Desktop & Dock pane answers from helper pid 200.
        #expect(ElementOwner.check(front: 100, expected: snap(pid: 200, host: 100), nodePid: 200, nodeIsRegularApp: false) == .acts)
        #expect(ElementOwner.check(front: 100, expected: snap(pid: 100), nodePid: 100, nodeIsRegularApp: true) == .acts)
    }

    @Test func anotherAppsElementNeverActs() {
        // A regular app's element, even one found under the front app's tree.
        #expect(ElementOwner.check(front: 100, expected: snap(pid: 300, host: 100), nodePid: 300, nodeIsRegularApp: true) == .otherApp)
        // The element's process changed since the table (another helper took its place).
        #expect(ElementOwner.check(front: 100, expected: snap(pid: 200, host: 100), nodePid: 201, nodeIsRegularApp: false) == .otherApp)
        // The table was read while another app was in front.
        #expect(ElementOwner.check(front: 100, expected: snap(pid: 50), nodePid: 50, nodeIsRegularApp: true) == .appChanged)
    }

    @Test func hostDefaultsToTheElementsOwnPid() {
        #expect(snap(pid: 7).host == 7)
        // The host is no part of the stale check: a re-read without it is the same element.
        #expect(ElementCheck.changed(snap(pid: 7, host: 3), snap(pid: 7)) == nil)
    }

    // ------------------------------------------------------------ the label beside an unnamed switch
    @Test func anUnnamedSwitchTakesTheLabelOnItsRow() {
        let texts: [(rect: [Double], text: String)] = [
            ([20, 100, 300, 16], "Automatically hide and show the Dock"),
            ([20, 130, 200, 16], "Animate opening applications"),
            ([20, 60, 120, 16], "Size"),
        ]
        #expect(ElementContext.rowLabel(control: [600, 98, 30, 20], texts: texts) == "Automatically hide and show the Dock")
        #expect(ElementContext.rowLabel(control: [600, 128, 30, 20], texts: texts) == "Animate opening applications")
        // No text on that row, or only text to its right: no label.
        #expect(ElementContext.rowLabel(control: [600, 300, 30, 20], texts: texts) == nil)
        #expect(ElementContext.rowLabel(control: [10, 98, 5, 20], texts: texts) == nil)
        // The nearest text on the left wins.
        let two: [(rect: [Double], text: String)] = [([20, 100, 100, 16], "Far"), ([300, 100, 100, 16], "Near")]
        #expect(ElementContext.rowLabel(control: [600, 98, 30, 20], texts: two) == "Near")
        #expect(ElementContext.rowControls.contains("AXCheckBox"))
    }
}
