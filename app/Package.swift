// swift-tools-version:5.9
import PackageDescription

let package = Package(
    name: "OCRnTrans2EpubApp",
    platforms: [.macOS(.v14)],
    targets: [
        .executableTarget(
            name: "OCRnTrans2EpubApp",
            path: "Sources/OCRnTrans2EpubApp"
        )
    ],
    swiftLanguageVersions: [.v5]
)
