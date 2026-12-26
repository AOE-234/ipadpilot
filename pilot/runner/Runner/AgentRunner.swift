// On-device half of iPad Pilot: a UI-test bundle that serves a tiny HTTP API on
// port 8100 and turns requests into public XCTest calls (XCUICoordinate,
// XCUIDevice, XCUIApplication, XCUIScreen). Nothing private, nothing jailbroken.
//
// Request:  POST /  with a JSON body {"op": "...", ...}
// Response: JSON, except op "screenshot" which returns image/png.

import XCTest
import Network

private let springboardID = "com.apple.springboard"

final class AgentRunner: XCTestCase {
    func testServe() throws {
        continueAfterFailure = true
        executionTimeAllowance = 60 * 60 * 24 * 365
        let server = try Server(port: 8100)
        server.start()
        NSLog("iPad Pilot runner listening on 8100")
        while true { RunLoop.main.run(until: Date().addingTimeInterval(1)) }
    }
}

// MARK: - HTTP over NWListener (one request per connection)

final class Server {
    let listener: NWListener
    init(port: UInt16) throws {
        let params = NWParameters.tcp
        params.allowLocalEndpointReuse = true
        listener = try NWListener(using: params, on: NWEndpoint.Port(rawValue: port)!)
    }
    func start() {
        listener.newConnectionHandler = { conn in
            conn.start(queue: .main)
            Server.read(conn, buffer: Data())
        }
        listener.start(queue: .main)
    }

    static func read(_ conn: NWConnection, buffer: Data) {
        conn.receive(minimumIncompleteLength: 1, maximumLength: 1 << 20) { data, _, done, err in
            var buf = buffer
            if let data { buf.append(data) }
            if let req = parse(buf) {
                let (status, type, body) = Handler.handle(req)
                var head = "HTTP/1.1 \(status) OK\r\nContent-Type: \(type)\r\n"
                head += "Content-Length: \(body.count)\r\nConnection: close\r\n\r\n"
                conn.send(content: Data(head.utf8) + body, completion: .contentProcessed { _ in conn.cancel() })
            } else if done || err != nil {
                conn.cancel()
            } else {
                read(conn, buffer: buf)
            }
        }
    }

    /// Returns the JSON body once the full request has arrived, else nil.
    static func parse(_ buf: Data) -> [String: Any]? {
        guard let sep = buf.range(of: Data("\r\n\r\n".utf8)) else { return nil }
        let head = String(decoding: buf[..<sep.lowerBound], as: UTF8.self).lowercased()
        var length = 0
        for line in head.split(separator: "\r\n") where line.hasPrefix("content-length:") {
            length = Int(line.dropFirst(15).trimmingCharacters(in: .whitespaces)) ?? 0
        }
        let body = buf[sep.upperBound...]
        guard body.count >= length else { return nil }
        if length == 0 { return [:] }
        return (try? JSONSerialization.jsonObject(with: body.prefix(length))) as? [String: Any] ?? [:]
    }
}

// MARK: - Commands

enum Handler {
    static func handle(_ req: [String: Any]) -> (Int, String, Data) {
        let op = req["op"] as? String ?? "status"
        do {
            if op == "screenshot" {
                return (200, "image/png", XCUIScreen.main.screenshot().pngRepresentation)
            }
            let result = try run(op, req)
            return (200, "application/json", json(["ok": true, "result": result]))
        } catch {
            return (500, "application/json", json(["ok": false, "error": "\(error)"]))
        }
    }

    static func json(_ o: Any) -> Data {
        (try? JSONSerialization.data(withJSONObject: o)) ?? Data("{}".utf8)
    }

    struct Failure: Error, CustomStringConvertible { let description: String }

    static func num(_ r: [String: Any], _ k: String, _ d: Double? = nil) throws -> Double {
        if let v = r[k] as? NSNumber { return v.doubleValue }
        if let d { return d }
        throw Failure(description: "missing number '\(k)'")
    }

    /// Absolute screen point in the current interface orientation. The anchor is the app whose
    /// frame defines the coordinate space (SpringBoard by default). If the host sends `space`
    /// ([w, h] of the screen in points) and the anchor's frame has the other orientation, we refuse
    /// rather than tap a rotated, wrong location.
    static func point(_ x: Double, _ y: Double, _ r: [String: Any]) throws -> XCUICoordinate {
        let app = XCUIApplication(bundleIdentifier: r["anchor"] as? String ?? springboardID)
        if let space = r["space"] as? [NSNumber], space.count == 2 {
            let f = app.frame
            if (f.width > f.height) != (space[0].doubleValue > space[1].doubleValue) {
                throw Failure(description: "anchor-orientation-mismatch frame=\(f.width)x\(f.height)")
            }
        }
        return app.coordinate(withNormalizedOffset: CGVector(dx: 0, dy: 0)).withOffset(CGVector(dx: x, dy: y))
    }

    static func run(_ op: String, _ r: [String: Any]) throws -> Any {
        switch op {
        case "status":
            let f = XCUIApplication(bundleIdentifier: springboardID).frame
            return ["springboardFrame": [f.minX, f.minY, f.width, f.height],
                    "orientation": XCUIDevice.shared.orientation.rawValue,
                    "screenScale": UIScreen.main.scale]

        case "tap":
            try point(try num(r, "x"), try num(r, "y"), r).tap(); return "tapped"

        case "double_tap":
            try point(try num(r, "x"), try num(r, "y"), r).doubleTap(); return "double-tapped"

        case "long_press":
            try point(try num(r, "x"), try num(r, "y"), r).press(forDuration: try num(r, "duration", 1.0))
            return "pressed"

        case "drag":
            // press -> move at velocity (pt/s) -> optional hold at the end -> lift.
            // Short press + high velocity is a swipe/fling; long press + hold is an icon drag.
            let from = try point(try num(r, "x1"), try num(r, "y1"), r)
            let to = try point(try num(r, "x2"), try num(r, "y2"), r)
            from.press(forDuration: try num(r, "press", 0.05), thenDragTo: to,
                       withVelocity: XCUIGestureVelocity(rawValue: CGFloat(try num(r, "velocity", 1000))),
                       thenHoldForDuration: try num(r, "hold", 0.0))
            return "dragged"

        case "type":
            guard let text = r["text"] as? String else { throw Failure(description: "missing 'text'") }
            let bundle = r["bundleId"] as? String ?? springboardID
            XCUIApplication(bundleIdentifier: bundle).typeText(text); return "typed"

        case "button":
            let name = r["name"] as? String ?? "home"
            switch name {
            case "home": XCUIDevice.shared.press(.home)
            default: throw Failure(description: "unsupported button \(name)")
            }
            return "pressed \(name)"

        case "launch":
            guard let b = r["bundleId"] as? String else { throw Failure(description: "missing 'bundleId'") }
            XCUIApplication(bundleIdentifier: b).activate(); return "activated \(b)"

        case "frame":
            let f = XCUIApplication(bundleIdentifier: r["bundleId"] as? String ?? springboardID).frame
            return [f.minX, f.minY, f.width, f.height]

        case "orientation":
            if let o = r["set"] as? Int, let v = UIDeviceOrientation(rawValue: o) { XCUIDevice.shared.orientation = v }
            return XCUIDevice.shared.orientation.rawValue

        case "foreground":
            // Public API has no "frontmost app" call, so the host passes candidate bundle ids.
            let ids = r["candidates"] as? [String] ?? []
            return ids.filter { XCUIApplication(bundleIdentifier: $0).state == .runningForeground }

        case "tree":
            let bundle = r["bundleId"] as? String ?? springboardID
            let maxDepth = Int(try num(r, "maxDepth", 60))
            let snap = try XCUIApplication(bundleIdentifier: bundle).snapshot()
            var out: [[String: Any]] = []
            flatten(snap, parent: -1, depth: 0, maxDepth: maxDepth, into: &out)
            return ["bundleId": bundle, "nodes": out]

        default:
            throw Failure(description: "unknown op \(op)")
        }
    }

    static func flatten(_ s: XCUIElementSnapshot, parent: Int, depth: Int, maxDepth: Int,
                        into out: inout [[String: Any]]) {
        let me = out.count
        let f = s.frame
        var n: [String: Any] = ["p": parent, "t": s.elementType.rawValue,
                                "f": [f.minX, f.minY, f.width, f.height].map { ($0 * 10).rounded() / 10 }]
        if !s.identifier.isEmpty { n["id"] = s.identifier }
        if !s.label.isEmpty { n["l"] = s.label }
        if let v = s.value { let sv = "\(v)"; if !sv.isEmpty { n["v"] = sv } }
        if let ph = s.placeholderValue, !ph.isEmpty { n["ph"] = ph }
        if !s.isEnabled { n["dis"] = true }
        if s.isSelected { n["sel"] = true }
        out.append(n)
        guard depth < maxDepth else { return }
        for c in s.children { flatten(c, parent: me, depth: depth + 1, maxDepth: maxDepth, into: &out) }
    }
}
