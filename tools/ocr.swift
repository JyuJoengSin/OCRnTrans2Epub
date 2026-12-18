import Foundation
import PDFKit
import Vision
import CoreGraphics
import CoreImage

// ocrntrans2epub-ocr: OCR pages of a PDF with Apple Vision.
// Output: JSON Lines, one object per page, stdout (or --out).
// Coordinates are in rendered-image pixels, origin top-left.

struct LineOut: Codable {
    let text: String
    let x0: Double
    let y0: Double
    let x1: Double
    let y1: Double
    let conf: Float
}

struct PageOut: Codable {
    let page: Int
    let width: Int
    let height: Int
    let inverted: Bool
    let lines: [LineOut]
    let elapsed: Double
}

struct Options {
    var pdf: String = ""
    var pages: String? = nil
    var scale: Double = 2.0
    var langs: [String] = ["en-US", "zh-Hans"]
    var autoDetect: Bool = true
    var workers: Int = 4
    var invert: String = "auto"
    var outPath: String? = nil
}

final class ResultStore {
    private let lock = NSLock()
    private var items: [PageOut?]
    private var done = 0
    private var lastReport = Date()
    init(count: Int) { items = Array(repeating: nil, count: count) }
    func set(_ i: Int, _ v: PageOut?, total: Int) {
        lock.lock()
        items[i] = v
        done += 1
        let now = Date()
        let shouldReport = (done == total) || (now.timeIntervalSince(lastReport) >= 10.0)
        if shouldReport { lastReport = now }
        lock.unlock()
        if shouldReport {
            FileHandle.standardError.write("progress \(done)/\(total)\n".data(using: .utf8)!)
        }
    }
    func take() -> [PageOut?] {
        lock.lock()
        defer { lock.unlock() }
        return items
    }
}

func fail(_ msg: String) -> Never {
    FileHandle.standardError.write((msg + "\n").data(using: .utf8)!)
    exit(2)
}

func parseArgs() -> Options {
    var o = Options()
    var args = Array(CommandLine.arguments.dropFirst())
    var i = 0
    while i < args.count {
        let a = args[i]
        func next() -> String {
            i += 1
            guard i < args.count else { fail("missing value for \(a)") }
            return args[i]
        }
        switch a {
        case "--pages": o.pages = next()
        case "--scale": o.scale = Double(next()) ?? 2.0
        case "--langs": o.langs = next().split(separator: ",").map(String.init)
        case "--workers": o.workers = max(1, min(16, Int(next()) ?? 4))
        case "--invert": o.invert = next()
        case "--out": o.outPath = next()
        case "--auto-detect": o.autoDetect = (next() != "false")
        case "--no-auto-detect": o.autoDetect = false
        case "-h", "--help":
            print("usage: ocrntrans2epub-ocr <pdf> [--pages 0-694,10] [--scale 2.0] [--langs en-US,zh-Hans] [--workers 4] [--invert auto|yes|no] [--out file.jsonl] [--no-auto-detect]")
            exit(0)
        default:
            if a.hasPrefix("-") { fail("unknown option \(a)") }
            if o.pdf.isEmpty { o.pdf = a } else { fail("unexpected argument \(a)") }
        }
        i += 1
    }
    if o.pdf.isEmpty { fail("pdf path required") }
    return o
}

func parsePages(_ spec: String?, total: Int) -> [Int] {
    guard let spec = spec, !spec.trimmingCharacters(in: .whitespaces).isEmpty else {
        return Array(0..<total)
    }
    var out: [Int] = []
    var seen = Set<Int>()
    for part in spec.split(separator: ",") {
        let s = part.trimmingCharacters(in: .whitespaces)
        if s.isEmpty { continue }
        if let dash = s.firstIndex(of: "-") {
            let a = Int(s[..<dash]) ?? -1
            let b = Int(s[s.index(after: dash)...]) ?? -1
            if a >= 0 && b >= a {
                for p in a...b where p < total && !seen.contains(p) {
                    seen.insert(p); out.append(p)
                }
            }
        } else if let p = Int(s), p >= 0, p < total, !seen.contains(p) {
            seen.insert(p); out.append(p)
        }
    }
    return out
}

func invertImage(_ img: CGImage) -> CGImage {
    let ci = CIImage(cgImage: img)
    guard let f = CIFilter(name: "CIColorInvert") else { return img }
    f.setValue(ci, forKey: kCIInputImageKey)
    guard let out = f.outputImage,
          let cg = CIContext().createCGImage(out, from: out.extent) else { return img }
    return cg
}

func shouldInvert(ctx: CGContext, w: Int, h: Int, mode: String) -> Bool {
    if mode == "yes" { return true }
    if mode == "no" { return false }
    guard let data = ctx.data else { return false }
    let p = data.bindMemory(to: UInt8.self, capacity: w * h * 4)
    var sum = 0.0
    var n = 0
    let step = max(1, (w * h) / 2000)
    var i = 0
    while i < w * h {
        let o = i * 4
        sum += 0.299 * Double(p[o]) + 0.587 * Double(p[o + 1]) + 0.114 * Double(p[o + 2])
        n += 1
        i += step
    }
    return (sum / Double(max(n, 1))) < 128.0
}

func sortReadingOrder(_ lines: [LineOut]) -> [LineOut] {
    if lines.isEmpty { return lines }
    let sorted = lines.sorted { ($0.y0 + $0.y1) < ($1.y0 + $1.y1) }
    var rows: [[LineOut]] = []
    for l in sorted {
        let cy = (l.y0 + l.y1) / 2
        let h = max(l.y1 - l.y0, 1.0)
        if let last = rows.last {
            let lcy = (last[0].y0 + last[0].y1) / 2
            let lh = max(last[0].y1 - last[0].y0, 1.0)
            if abs(cy - lcy) <= max(h, lh) * 0.6 {
                rows[rows.count - 1].append(l)
                continue
            }
        }
        rows.append([l])
    }
    return rows.flatMap { $0.sorted { $0.x0 < $1.x0 } }
}

func processPage(doc: PDFDocument, pageIndex: Int, opts: Options) -> PageOut? {
    guard let page = doc.page(at: pageIndex) else { return nil }
    let start = Date()
    let bounds = page.bounds(for: .mediaBox)
    let w = Int((bounds.width * opts.scale).rounded())
    let h = Int((bounds.height * opts.scale).rounded())
    guard w > 0, h > 0 else { return nil }
    guard let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0,
                              space: CGColorSpaceCreateDeviceRGB(),
                              bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return nil }
    ctx.setFillColor(CGColor(red: 1, green: 1, blue: 1, alpha: 1))
    ctx.fill(CGRect(x: 0, y: 0, width: w, height: h))
    ctx.scaleBy(x: CGFloat(opts.scale), y: CGFloat(opts.scale))
    ctx.translateBy(x: -bounds.origin.x, y: -bounds.origin.y)
    page.draw(with: .mediaBox, to: ctx)
    guard var img = ctx.makeImage() else { return nil }

    let inverted = shouldInvert(ctx: ctx, w: w, h: h, mode: opts.invert)
    if inverted { img = invertImage(img) }

    let req = VNRecognizeTextRequest()
    req.recognitionLevel = .accurate
    req.usesLanguageCorrection = true
    req.recognitionLanguages = opts.langs
    req.automaticallyDetectsLanguage = opts.autoDetect
    let handler = VNImageRequestHandler(cgImage: img, options: [:])
    do {
        try handler.perform([req])
    } catch {
        return nil
    }

    var boxes: [LineOut] = []
    for obs in req.results ?? [] {
        guard let cand = obs.topCandidates(1).first else { continue }
        let bb = obs.boundingBox
        let x0 = Double(bb.minX) * Double(w)
        let x1 = Double(bb.maxX) * Double(w)
        let y0 = (1.0 - Double(bb.maxY)) * Double(h)
        let y1 = (1.0 - Double(bb.minY)) * Double(h)
        boxes.append(LineOut(text: cand.string, x0: x0, y0: y0, x1: x1, y1: y1, conf: cand.confidence))
    }
    let ordered = sortReadingOrder(boxes)
    return PageOut(page: pageIndex, width: w, height: h, inverted: inverted,
                   lines: ordered, elapsed: Date().timeIntervalSince(start))
}

let opts = parseArgs()
let url = URL(fileURLWithPath: opts.pdf)
guard let probeDoc = PDFDocument(url: url) else { fail("cannot open pdf: \(opts.pdf)") }
let totalPages = probeDoc.pageCount
let pageList = parsePages(opts.pages, total: totalPages)
if pageList.isEmpty { fail("no pages selected") }

let n = pageList.count
let workers = min(opts.workers, n)
let store = ResultStore(count: n)

DispatchQueue.concurrentPerform(iterations: workers) { wi in
    guard let doc = PDFDocument(url: url) else { return }
    let start = wi * n / workers
    let end = (wi + 1) * n / workers
    for k in start..<end {
        let res = processPage(doc: doc, pageIndex: pageList[k], opts: opts)
        store.set(k, res, total: n)
    }
}

let results = store.take()
let enc = JSONEncoder()
enc.outputFormatting = []
let outURL = opts.outPath.map { URL(fileURLWithPath: $0) }
var outHandle: FileHandle? = nil
if let u = outURL {
    FileManager.default.createFile(atPath: u.path, contents: nil)
    outHandle = try? FileHandle(forWritingTo: u)
}
for item in results {
    guard let page = item else { continue }
    guard let data = try? enc.encode(page) else { continue }
    var line = data
    line.append(0x0A)
    if let h = outHandle {
        h.write(line)
    } else {
        FileHandle.standardOutput.write(line)
    }
}
try? outHandle?.close()
