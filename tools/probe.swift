import Foundation
import PDFKit

let fm = FileManager.default
let inputDir = CommandLine.arguments.count > 1 ? CommandLine.arguments[1] : "input"
let url = URL(fileURLWithPath: inputDir)
guard let files = try? fm.contentsOfDirectory(at: url, includingPropertiesForKeys: nil) else {
    print("无法读取目录: \(inputDir)")
    exit(1)
}
for f in files where f.pathExtension.lowercased() == "pdf" {
    guard let doc = PDFDocument(url: f) else {
        print("\(f.lastPathComponent): 无法打开")
        continue
    }
    let n = doc.pageCount
    var total = 0
    var empty = 0
    var sample = ""
    for i in 0..<n {
        let t = doc.page(at: i)?.string ?? ""
        let c = t.trimmingCharacters(in: .whitespacesAndNewlines).count
        total += c
        if c < 20 { empty += 1 }
        if sample.isEmpty && c > 20 { sample = String(t.prefix(300)).replacingOccurrences(of: "\n", with: " / ") }
    }
    print("=== \(f.lastPathComponent)")
    print("pages=\(n) total_chars=\(total) avg=\(n > 0 ? total / n : 0) near_empty_pages=\(empty)")
    print("sample: \(sample.prefix(200))")
}
