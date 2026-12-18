// swift-tools-version:5.9
import PackageDescription

let package = Package(
    name: "PDF2EPUBApp",
    platforms: [.macOS(.v14)],
    targets: [
        .executableTarget(
            name: "PDF2EPUBApp",
            path: "Sources/PDF2EPUBApp"
        )
    ],
    swiftLanguageVersions: [.v5]
)
