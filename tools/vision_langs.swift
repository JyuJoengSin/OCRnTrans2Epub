import Foundation
import Vision

for rev in [VNRecognizeTextRequestRevision1, VNRecognizeTextRequestRevision2, VNRecognizeTextRequestRevision3] {
    let langs = (try? VNRecognizeTextRequest.supportedRecognitionLanguages(for: .accurate, revision: rev)) ?? []
    print("revision \(rev): count=\(langs.count) zh=\(langs.filter { $0.hasPrefix("zh") }) en=\(langs.filter { $0.hasPrefix("en") })")
}
print("current revision:", VNRecognizeTextRequest.currentRevision)
