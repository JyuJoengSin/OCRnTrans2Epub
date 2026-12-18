import Foundation
import PDFKit
import Vision
import CoreGraphics

// line-ocr: re-OCR regions of a PDF at high resolution.
//
// Single-region mode:
//   line-ocr <pdf> <page> <x0> <y0> <x1> <y1> [scale] [pad] [langs] [auto]
// Batch mode (one Vision session, faster):
//   line-ocr --batch <regions.json> <pdf> [--scale 2.0] [--pad 2.0] [--langs en-US] [--auto]
//     regions.json: [{"page":35,"x0":...,"y0":...,"x1":...,"y1":...}, ...]
// Coordinates are in rendered pixels at renderScale (default 2.0), origin top-left.

func fail(_ m: String) -> Never {
    FileHandle.standardError.write((m + "\n").data(using: .utf8)!)
    exit(2)
}

struct Region: Codable {
    let page: Int
    let x0: Double
    let y0: Double
    let x1: Double
    let y1: Double
}

struct LineOut: Codable {
    let text: String
    let conf: Float
    let x0: Int
    let y0: Int
    let x1: Int
    let y1: Int
}

struct RegionOut: Codable {
    let index: Int
    let page: Int
    let lines: [LineOut]
}

func renderPage(_ page: PDFPage, scale: CGFloat) -> CGImage? {
    let bounds = page.bounds(for: .mediaBox)
    let w = Int((bounds.width * scale).rounded())
    let h = Int((bounds.height * scale).rounded())
    guard w > 0, h > 0,
          let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0,
                              space: CGColorSpaceCreateDeviceRGB(),
                              bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return nil }
    ctx.setFillColor(CGColor(red: 1, green: 1, blue: 1, alpha: 1))
    ctx.fill(CGRect(x: 0, y: 0, width: w, height: h))
    ctx.scaleBy(x: scale, y: scale)
    ctx.translateBy(x: -bounds.origin.x, y: -bounds.origin.y)
    page.draw(with: .mediaBox, to: ctx)
    return ctx.makeImage()
}

func upscale(_ img: CGImage, by factor: CGFloat) -> CGImage? {
    let w = Int(CGFloat(img.width) * factor)
    let h = Int(CGFloat(img.height) * factor)
    guard w > 0, h > 0,
          let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0,
                              space: CGColorSpaceCreateDeviceRGB(),
                              bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return nil }
    ctx.interpolationQuality = .high
    ctx.draw(img, in: CGRect(x: 0, y: 0, width: w, height: h))
    return ctx.makeImage()
}

let argv = Array(CommandLine.arguments.dropFirst())
if argv.isEmpty { fail("usage: see header") }

var batchPath: String? = nil
var pdfPath: String = ""
var opts: [String: String] = [:]
var positional: [String] = []
var i = 0
while i < argv.count {
    let a = argv[i]
    if a == "--batch" {
        i += 1
        guard i < argv.count else { fail("missing --batch path") }
        batchPath = argv[i]
    } else if a.hasPrefix("--") {
        let key = String(a.dropFirst(2))
        if key == "auto" {
            opts[key] = "1"
        } else {
            i += 1
            guard i < argv.count else { fail("missing value for \(a)") }
            opts[key] = argv[i]
        }
    } else {
        positional.append(a)
    }
    i += 1
}

let scale: CGFloat = CGFloat(Double(opts["scale"] ?? "2.0") ?? 2.0)
let pad: CGFloat = CGFloat(Double(opts["pad"] ?? "2.0") ?? 2.0)
let langs: [String] = (opts["langs"] ?? "en-US").split(separator: ",").map(String.init)
let autoDetect = opts["auto"] != nil
let upFactor: CGFloat = 2.0

if let bp = batchPath {
    guard !positional.isEmpty else { fail("batch mode needs <pdf>") }
    pdfPath = positional[0]
    guard let doc = PDFDocument(url: URL(fileURLWithPath: pdfPath)) else { fail("cannot open pdf") }
    guard let data = FileManager.default.contents(atPath: bp),
          let regions = try? JSONDecoder().decode([Region].self, from: data) else { fail("bad regions json") }

    var pageCache: [Int: CGImage] = [:]
    var results: [RegionOut] = []
    var idx = 0
    for reg in regions {
        guard let page = doc.page(at: reg.page) else {
            results.append(RegionOut(index: idx, page: reg.page, lines: []))
            idx += 1
            continue
        }
        var full = pageCache[reg.page]
        if full == nil {
            full = renderPage(page, scale: scale)
            pageCache[reg.page] = full
        }
        guard let fullImg = full else {
            results.append(RegionOut(index: idx, page: reg.page, lines: []))
            idx += 1
            continue
        }
        let w = fullImg.width, h = fullImg.height
        let cx0 = max(0, Int((reg.x0 - Double(pad)).rounded(.down)))
        let cy0 = max(0, Int((reg.y0 - Double(pad)).rounded(.down)))
        let cx1 = min(w, Int((reg.x1 + Double(pad)).rounded(.up)))
        let cy1 = min(h, Int((reg.y1 + Double(pad)).rounded(.up)))
        if cx1 <= cx0 || cy1 <= cy0 {
            results.append(RegionOut(index: idx, page: reg.page, lines: []))
            idx += 1
            continue
        }
        guard let cropped = fullImg.cropping(to: CGRect(x: cx0, y: cy0, width: cx1 - cx0, height: cy1 - cy0)),
              let up = upscale(cropped, by: upFactor) else {
            results.append(RegionOut(index: idx, page: reg.page, lines: []))
            idx += 1
            continue
        }
        let req = VNRecognizeTextRequest()
        req.recognitionLevel = .accurate
        req.usesLanguageCorrection = true
        req.recognitionLanguages = langs
        req.automaticallyDetectsLanguage = autoDetect
        let handler = VNImageRequestHandler(cgImage: up, options: [:])
        do { try handler.perform([req]) } catch {
            results.append(RegionOut(index: idx, page: reg.page, lines: []))
            idx += 1
            continue
        }
        let outLines: [LineOut] = (req.results ?? []).compactMap { o in
            guard let c = o.topCandidates(1).first else { return nil }
            let bb = o.boundingBox
            return LineOut(
                text: c.string,
                conf: c.confidence,
                x0: Int(Double(bb.minX) * Double(up.width) / Double(upFactor) + Double(cx0)),
                y0: Int((1 - Double(bb.maxY)) * Double(up.height) / Double(upFactor) + Double(cy0)),
                x1: Int(Double(bb.maxX) * Double(up.width) / Double(upFactor) + Double(cx0)),
                y1: Int((1 - Double(bb.minY)) * Double(up.height) / Double(upFactor) + Double(cy0))
            )
        }
        results.append(RegionOut(index: idx, page: reg.page, lines: outLines))
        idx += 1
    }
    let enc = JSONEncoder()
    enc.outputFormatting = []
    if let out = try? enc.encode(results) {
        FileHandle.standardOutput.write(out)
    }
    exit(0)
}

// single-region mode
guard positional.count >= 6,
      let doc = PDFDocument(url: URL(fileURLWithPath: positional[0])),
      let pi = Int(positional[1]), let page = doc.page(at: pi),
      let rx0 = Double(positional[2]), let ry0 = Double(positional[3]),
      let rx1 = Double(positional[4]), let ry1 = Double(positional[5]) else { fail("args") }
guard let full = renderPage(page, scale: scale) else { exit(1) }
let w = full.width, h = full.height
let cx0 = max(0, Int((rx0 - Double(pad)).rounded(.down)))
let cy0 = max(0, Int((ry0 - Double(pad)).rounded(.down)))
let cx1 = min(w, Int((rx1 + Double(pad)).rounded(.up)))
let cy1 = min(h, Int((ry1 + Double(pad)).rounded(.up)))
guard cx1 > cx0, cy1 > cy0,
      let cropped = full.cropping(to: CGRect(x: cx0, y: cy0, width: cx1 - cx0, height: cy1 - cy0)),
      let up = upscale(cropped, by: upFactor) else { fail("crop") }
let req = VNRecognizeTextRequest()
req.recognitionLevel = .accurate
req.usesLanguageCorrection = true
req.recognitionLanguages = langs
req.automaticallyDetectsLanguage = autoDetect
let handler = VNImageRequestHandler(cgImage: up, options: [:])
do { try handler.perform([req]) } catch { print("error: \(error)"); exit(1) }
let lines: [LineOut] = (req.results ?? []).compactMap { o in
    guard let c = o.topCandidates(1).first else { return nil }
    let bb = o.boundingBox
    return LineOut(
        text: c.string,
        conf: c.confidence,
        x0: Int(Double(bb.minX) * Double(up.width) / Double(upFactor) + Double(cx0)),
        y0: Int((1 - Double(bb.maxY)) * Double(up.height) / Double(upFactor) + Double(cy0)),
        x1: Int(Double(bb.maxX) * Double(up.width) / Double(upFactor) + Double(cx0)),
        y1: Int((1 - Double(bb.minY)) * Double(up.height) / Double(upFactor) + Double(cy0))
    )
}
let enc = JSONEncoder()
enc.outputFormatting = []
FileHandle.standardOutput.write((try? enc.encode(lines)) ?? Data())
