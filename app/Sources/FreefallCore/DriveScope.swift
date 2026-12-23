import Foundation

/// Fork (carlos/drive-privacy-typing-uitest): what Drive may show of the screen.
///
/// Drive works in one window: the front window of the app in front. The brain sees that window, the
/// sheets, popups, menus and floating panels that belong to it, the part of the menu bar with that app's
/// menus, and macOS's own permission prompts. Everything else is black before a frame leaves this Mac:
/// other apps, other windows of the same app (another browser window is another person's mail), the
/// desktop, the Dock, notifications, status items and Freefall's own windows.
///
/// Pure, so the rule is testable without a screen. Unknown means hidden.
public struct ScopeWindow: Equatable, Sendable {
    public var number: Int
    public var pid: Int32
    public var layer: Int
    public var x, y, w, h: Double
    public var alpha: Double
    public var title: String
    public var owner: String

    public init(number: Int, pid: Int32, layer: Int, x: Double, y: Double, w: Double, h: Double, alpha: Double = 1,
                title: String = "", owner: String = "") {
        self.number = number
        self.pid = pid
        self.layer = layer
        self.x = x; self.y = y; self.w = w; self.h = h
        self.alpha = alpha
        self.title = title
        self.owner = owner
    }

    public func contains(_ px: Double, _ py: Double) -> Bool { px >= x && px < x + w && py >= y && py < y + h }
    func centreInside(_ o: ScopeWindow) -> Bool { o.contains(x + w / 2, y + h / 2) }
}

/// The front app's focused window, as accessibility reports it.
public struct ScopeFocus: Equatable, Sendable {
    public var x, y, w, h: Double
    public var title: String
    public init(x: Double, y: Double, w: Double, h: Double, title: String) {
        self.x = x; self.y = y; self.w = w; self.h = h
        self.title = title
    }
}

public struct DrivePlan: Equatable, Sendable {
    /// The app whose window is shown; nil when nothing is.
    public var pid: Int32?
    /// The window Drive works in.
    public var main: Int?
    /// Everything that may be shown, front to back.
    public var shown: [ScopeWindow] = []
    /// The part of the menu bar with that app's menus.
    public var menuBar: ScopeWindow?
    /// Every window on the screen now (to tell a closed window from a hidden one).
    public var onScreen: Set<Int> = []
    /// The other windows of that app on the screen: not shown.
    public var behind: [ScopeWindow] = []
    public var numbers: Set<Int> { Set(shown.map(\.number)) }
    public init() {}

    /// Rectangles the picture keeps, of the windows the capture filter holds (`live`).
    public func rects(live: Set<Int>) -> [(x: Double, y: Double, w: Double, h: Double)] {
        (shown.filter { live.contains($0.number) } + [menuBar].compactMap { $0 }).map { ($0.x, $0.y, $0.w, $0.h) }
    }

    /// The filter `live` still holds a window that must not be seen any more: such a picture is dropped.
    public func overshows(live: Set<Int>) -> Bool { !live.intersection(onScreen).isSubset(of: numbers) }

    /// What the windows of the app in front are called now.
    public var titles: [Int: String] { Dictionary((shown + behind).map { ($0.number, $0.title) }) { a, _ in a } }

    /// The picture certainly does not show this field of the app in front (Quartz points): its window (`owner`, as
    /// accessibility gave it) is one of those `behind`, or a macOS prompt lies over all of it. `live`: the windows the
    /// capture filter holds; only a prompt in it covers, and a window in it is shown. `then`: `titles` as the search for
    /// fields began; one that is another now may be the owner. When the owner cannot be told, the answer is no.
    public func hides(_ field: (x: Double, y: Double, w: Double, h: Double), in owner: ScopeFocus?, live: Set<Int>, then: [Int: String]) -> Bool {
        let covered = shown.first { w in
            live.contains(w.number) && DriveScope.systemPrompts.contains(w.owner) && w.alpha >= 1 && w.x <= field.x && w.y <= field.y
                && w.x + w.w >= field.x + field.w && w.y + w.h >= field.y + field.h
        }
        guard let main = shown.firstIndex(where: { $0.number == main }) else { return covered != nil }
        if let covered, let at = shown.firstIndex(of: covered), at < main { return true }
        guard let owner, !owner.title.isEmpty else { return false }
        func near(_ w: ScopeWindow) -> Bool {
            abs(w.x - owner.x) <= 3 && abs(w.y - owner.y) <= 3 && abs(w.w - owner.w) <= 3 && abs(w.h - owner.h) <= 3
        }
        return behind.contains { near($0) && !live.contains($0.number) && !$0.title.isEmpty && DriveScope.sameTitle($0.title, owner.title) }
            && !shown.contains { $0.title != then[$0.number] ?? "" || $0.title.isEmpty ? near($0) : DriveScope.sameTitle($0.title, owner.title) }
    }
}

public enum DriveScope {
    /// macOS's own prompts: permission, password and "Open With" questions. They belong to whatever is in front.
    public static let systemPrompts: Set<String> = [
        "SecurityAgent", "UserNotificationCenter", "CoreServicesUIAgent", "coreautha", "coreauthd", "LocalAuthenticationRemoteService",
        "universalAccessAuthWarn", "authorizationhost",
    ]

    /// The system prompts on the screen, front to back.
    public static func prompts(_ windows: [ScopeWindow]) -> [ScopeWindow] {
        windows.filter { systemPrompts.contains($0.owner) && $0.alpha > 0 && $0.w >= 40 && $0.h >= 40 && $0.layer >= 0 }
    }

    /// The app that is worked in: the one in front, or under a macOS prompt that is, that of the top ordinary window.
    public static func worked(front: Int32?, windows: [ScopeWindow], own: Int32) -> Int32? {
        let prompts = prompts(windows)
        guard front.map({ pid in prompts.contains { $0.pid == pid } }) ?? !prompts.isEmpty else { return front }
        return windows.first { $0.layer == 0 && $0.alpha > 0 && $0.w >= 40 && $0.h >= 40 && $0.pid != own && !systemPrompts.contains($0.owner) }?.pid
    }

    /// A window of another app lies over the frontmost window of `pid`. Small ones (the 66 x 20 input marker), panels, macOS's
    /// prompts and Freefall's own do not count. False when `pid` shows no window.
    public static func isCovered(_ pid: Int32, windows: [ScopeWindow], own: Int32) -> Bool {
        let normal = windows.filter { $0.layer == 0 && $0.alpha > 0 && $0.w >= 40 && $0.h >= 40 && $0.pid != own && !systemPrompts.contains($0.owner) }
        guard let at = normal.firstIndex(where: { $0.pid == pid }) else { return false }
        let top = normal[at]
        return normal[..<at].contains { w in
            w.x < top.x + top.w && w.x + w.w > top.x && w.y < top.y + top.h && w.y + w.h > top.y
        }
    }

    /// Where to click a control at `f`: its centre, or, when a prompt lies over that, the middle of the largest part
    /// no prompt covers. nil: they cover all of it.
    public static func freePoint(_ f: (x: Double, y: Double, w: Double, h: Double), prompts: [ScopeWindow]) -> (x: Double, y: Double)? {
        let centre = (x: f.x + f.w / 2, y: f.y + f.h / 2)
        guard prompts.contains(where: { $0.contains(centre.x, centre.y) }) else { return centre }
        var free = [f]
        for p in prompts {
            free = free.flatMap { r -> [(x: Double, y: Double, w: Double, h: Double)] in
                let right = r.x + r.w, bottom = r.y + r.h
                guard p.x < right, p.x + p.w > r.x, p.y < bottom, p.y + p.h > r.y else { return [r] }
                return [(r.x, r.y, p.x - r.x, r.h), (p.x + p.w, r.y, right - p.x - p.w, r.h), (r.x, r.y, r.w, p.y - r.y), (r.x, p.y + p.h, r.w, bottom - p.y - p.h)]
                    .filter { $0.w >= 6 && $0.h >= 6 }
            }
        }
        return free.max { $0.w * $0.h < $1.w * $1.h }.map { ($0.x + $0.w / 2, $0.y + $0.h / 2) }
    }

    /// The system prompt these events would answer: the mouse pressed over it, any key or text while it has the
    /// keyboard (`keysTo`: the processes that may), and Return, Escape, Space or cmd+. unless it is `sure` that the
    /// app in front has the keyboard.
    /// `node`: the process of an element that is to be pressed.
    public static func answered(by planned: [OSEvent], held: [String], node: Int32?, windows: [ScopeWindow], keysTo: Set<Int32>, sure: Bool,
                                pointer: (x: Double, y: Double)) -> ScopeWindow? {
        let prompts = prompts(windows)
        guard let first = prompts.first else { return nil }
        if let node, let its = prompts.first(where: { $0.pid == node }) { return its }
        let typing = prompts.first { keysTo.contains($0.pid) }
        var at = pointer
        for e in planned {
            if let x = e.x, let y = e.y { at = (x, y) }
            switch e.kind {
            case .mouseDown:  // letting go alone presses nothing, and is never held back
                if let hit = prompts.first(where: { $0.contains(at.x, at.y) }) { return hit }
            case .keyDown:
                if let typing { return typing }
                if sure { continue }
                let key = e.key.map { Keys.normalize($0) ?? $0 } ?? ""
                let cmd = e.flags & (Keys.modifierFlags["cmd"] ?? 0) != 0 || held.contains { ($0 as String).hasSuffix("cmd") }
                if ["return", "escape", "space"].contains(key) || (cmd && key == ".") { return first }
            case .unicode:
                if let typing { return typing }
                if !sure, e.text?.contains(where: \.isNewline) == true { return first }
            default: break
            }
        }
        return nil
    }

    public static let browsers: Set<String> = [
        "com.apple.Safari", "com.apple.SafariTechnologyPreview", "com.google.Chrome", "com.google.Chrome.beta", "com.google.Chrome.dev",
        "com.google.Chrome.canary", "org.chromium.Chromium", "com.microsoft.edgemac", "com.brave.Browser", "com.vivaldi.Vivaldi",
        "com.operasoftware.Opera", "company.thebrowser.Browser", "company.thebrowser.dia", "org.mozilla.firefox", "org.mozilla.nightly",
        "com.kagi.kagimacOS", "app.zen-browser.zen", "com.openai.atlas", "ai.perplexity.comet",
    ]
    static let cursorLevel = 1_000_000  // the pointer, the capture dot: never content

    /// `windows`: every on-screen window, front to back. `front`: the app in front (not Freefall).
    /// `menuWidth`: how far that app's menus reach from the left edge; nil hides the menu bar.
    public static func plan(windows: [ScopeWindow], front: Int32?, own: Int32, focus: ScopeFocus?, isBrowser: Bool,
                            menuWidth: Double?) -> DrivePlan {
        var out = DrivePlan()
        out.onScreen = Set(windows.map(\.number))
        let visible = windows.filter { $0.alpha > 0 && $0.w > 1 && $0.h > 1 && $0.pid != own && $0.layer >= 0 && $0.layer < cursorLevel }
        var ids = Set(visible.filter { systemPrompts.contains($0.owner) }.map(\.number))
        if let front, front != own {
            let mine = visible.enumerated().filter { $0.element.pid == front }
            if let main = mainWindow(mine.map(\.element), focus: focus) {
                out.pid = front
                out.main = main.number
                ids.insert(main.number)
                let at = visible.firstIndex { $0.number == main.number } ?? 0
                for (i, w) in mine where w.number != main.number {
                    if w.layer > 0 {
                        // Its menus, popups and panels. A browser's titled one is another page (picture in picture).
                        if !isBrowser || w.title.isEmpty { ids.insert(w.number) }
                    } else if i < at, w.title.isEmpty {
                        ids.insert(w.number)  // a sheet, a suggestion list: untitled and on top
                    }
                }
                // Focus is in an untitled sheet: the window it hangs on is the one being worked in.
                if main.title.isEmpty, main.layer == 0,
                   let parent = visible[(at + 1)...].first(where: { $0.pid == front && $0.layer == 0 && !$0.title.isEmpty }),
                   main.centreInside(parent) {
                    ids.insert(parent.number)
                }
                if let width = menuWidth, width > 0,
                   var bar = visible.first(where: { $0.owner == "Window Server" && $0.title == "Menubar" && $0.contains(main.x + 1, $0.y) })
                       ?? visible.first(where: { $0.owner == "Window Server" && $0.title == "Menubar" }) {
                    bar.w = min(bar.w, width)
                    out.menuBar = bar
                }
            }
        }
        out.shown = visible.filter { ids.contains($0.number) }
        out.behind = visible.filter { $0.pid == out.pid && !ids.contains($0.number) }
        return out
    }

    /// The window the user works in: the one accessibility calls focused, matched by its frame. Without
    /// accessibility, the app's topmost titled window. A focused window that matches nothing on screen
    /// (moving, minimised, on another Space) hides everything until it does.
    static func mainWindow(_ mine: [ScopeWindow], focus: ScopeFocus?) -> ScopeWindow? {
        let normal = mine.filter { $0.layer == 0 && $0.w >= 40 && $0.h >= 40 }
        guard let f = focus else { return normal.first { !$0.title.isEmpty } ?? normal.first }
        let near = mine.filter { abs($0.x - f.x) <= 3 && abs($0.y - f.y) <= 3 && abs($0.w - f.w) <= 3 && abs($0.h - f.h) <= 3 }
        if near.isEmpty {  // mid-animation: only an exact, unique title still tells
            let named = normal.filter { !f.title.isEmpty && $0.title == f.title }
            return named.count == 1 ? named.first : nil
        }
        // Two windows of one app can share a frame (maximised): the title decides, else the one on top.
        return near.first { sameTitle($0.title, f.title) } ?? (near.contains { !$0.title.isEmpty } && !f.title.isEmpty && near.count > 1
            ? nil : near.first)
    }

    /// May the element table hold this dialog, sheet, popover or menu of the app in front? Only what the
    /// picture shows: something in the front window (`inFront`), or one of the `shown` windows. Another
    /// dialog of the app is black in the picture, so its text stays here too.
    public static func shows(container c: ScopeFocus, menu: Bool, inFront: Bool, shown: [ScopeWindow]) -> Bool {
        if inFront { return true }
        return shown.contains { w in
            // A menu's window has a margin around what accessibility calls the menu.
            if menu, w.layer > 0 { return w.contains(c.x + c.w / 2, c.y + c.h / 2) }
            return abs(w.x - c.x) <= 12 && abs(w.y - c.y) <= 12 && abs(w.w - c.w) <= 24 && abs(w.h - c.h) <= 24 && sameTitle(w.title, c.title)
        }
    }

    /// The app a picture belongs to when no app's window is in it: the system prompt it shows.
    public static func promptOwner(_ plan: DrivePlan, seen: Set<Int>) -> String? {
        plan.shown.first { seen.contains($0.number) && systemPrompts.contains($0.owner) }?.owner
    }

    /// Browsers add their own name to one of the two titles ("Inbox" and "Inbox - Google Chrome").
    static func sameTitle(_ a: String, _ b: String) -> Bool {
        guard !a.isEmpty, !b.isEmpty else { return a == b }
        return a == b || a.hasPrefix(b) || b.hasPrefix(a)
    }

    /// The windows a click or scroll can land on, front to back. `isTarget`: shown now, and either in the
    /// picture the line was planned on (`seen`) or opened since by the window that picture showed (its menu).
    /// Click-through windows (`through`) take nothing. The Dock's window covers the whole display and says
    /// nothing about where its bar is, so it is left out here; the caller asks what is under the point.
    public static func stack(windows: [ScopeWindow], plan: DrivePlan, seen: Set<Int>?, through: Set<Int>) -> [StackedWindow] {
        let allowed = plan.numbers
        let sameWindow = plan.main.map { seen?.contains($0) ?? true } ?? false
        return windows.compactMap { w in
            guard w.alpha > 0, w.layer < cursorLevel, !through.contains(w.number) else { return nil }
            if w.owner == "Dock", w.layer >= 0 { return nil }  // covers the display, takes clicks only on the bar
            if w.number == plan.menuBar?.number, let bar = plan.menuBar {
                return StackedWindow(x: bar.x, y: bar.y, w: bar.w, h: bar.h, isTarget: true, owner: w.owner)
            }
            let ok = allowed.contains(w.number) && (seen == nil || seen!.contains(w.number) || (sameWindow && w.pid == plan.pid))
            return StackedWindow(x: w.x, y: w.y, w: w.w, h: w.h, isTarget: ok, owner: w.owner)
        }
    }
}
