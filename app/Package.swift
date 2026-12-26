// swift-tools-version: 6.2
import PackageDescription

let package = Package(
    name: "Zayka",
    platforms: [.macOS(.v26)],
    targets: [.executableTarget(name: "Zayka", swiftSettings: [.swiftLanguageMode(.v5)])]
)
