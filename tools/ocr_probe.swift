import Foundation
import PDFKit
import Vision
import AppKit
import CoreImage

// 用法: swift ocr_probe.swift <pdf> <pageIndex> [scale] [invert:auto|yes|no]
guard CommandLine.arguments.count >= 3,
      let doc = PDFDocument(url: URL(fileURLWithPath: CommandLine.arguments[1])),
      let pageIdx = Int(CommandLine.arguments[2]),
      let page = doc.page(at: pageIdx) else {
    print("usage: ocr_probe.swift <pdf> <pageIndex> [scale] [invert]")
    exit(1)
}
let scale: CGFloat = CommandLine.arguments.count > 3 ? CGFloat(Double(CommandLine.arguments[3]) ?? 2.0) : 2.0
let invertMode: String = CommandLine.arguments.count > 4 ? CommandLine.arguments[4] : "auto"
let langArg: String = CommandLine.arguments.count > 5 ? CommandLine.arguments[5] : "en-US,zh-Hans"
let autoDetect: Bool = CommandLine.arguments.count > 6 ? (CommandLine.arguments[6] == "auto") : false
let bounds = page.bounds(for: .mediaBox)
let w = Int(bounds.width * scale)
let h = Int(bounds.height * scale)
guard let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0,
                          space: CGColorSpaceCreateDeviceRGB(),
                          bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { exit(1) }
ctx.setFillColor(CGColor(red: 1, green: 1, blue: 1, alpha: 1))
ctx.fill(CGRect(x: 0, y: 0, width: w, height: h))
ctx.scaleBy(x: scale, y: scale)
page.draw(with: .mediaBox, to: ctx)
guard var img = ctx.makeImage() else { exit(1) }

// 估计平均亮度决定是否反色
var doInvert = false
if invertMode == "yes" { doInvert = true }
else if invertMode == "auto" {
    if let data = ctx.data {
        let p = data.bindMemory(to: UInt8.self, capacity: w * h * 4)
        var sum = 0.0
        var n = 0
        let step = max(1, (w * h) / 2000)
        var i = 0
        while i < w * h {
            let o = i * 4
            sum += 0.299 * Double(p[o]) + 0.587 * Double(p[o+1]) + 0.114 * Double(p[o+2])
            n += 1
            i += step
        }
        doInvert = (sum / Double(max(n, 1))) < 128.0
    }
}
if doInvert {
    let ci = CIImage(cgImage: img)
    if let f = CIFilter(name: "CIColorInvert") {
        f.setValue(ci, forKey: kCIInputImageKey)
        if let out = f.outputImage, let cg = CIContext().createCGImage(out, from: out.extent) { img = cg }
    }
}

let req = VNRecognizeTextRequest()
req.recognitionLevel = .accurate
req.usesLanguageCorrection = true
req.recognitionLanguages = langArg.split(separator: ",").map(String.init)
req.automaticallyDetectsLanguage = autoDetect
let start = Date()
let handler = VNImageRequestHandler(cgImage: img, options: [:])
do {
    try handler.perform([req])
} catch {
    print("OCR error: \(error)")
    exit(1)
}
let elapsed = Date().timeIntervalSince(start)
let obs = req.results ?? []
print("page=\(pageIdx) inverted=\(doInvert) langs=\(req.recognitionLanguages) autoDetect=\(req.automaticallyDetectsLanguage) size=\(w)x\(h) blocks=\(obs.count) elapsed=\(String(format: "%.2f", elapsed))s")
var out = ""
for o in obs {
    if let c = o.topCandidates(1).first { out += c.string + "\n" }
}
print("chars=\(out.count)")
print(out)
