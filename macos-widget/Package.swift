// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "M4MinerWidget",
    platforms: [
        .macOS(.v14),
    ],
    products: [
        .executable(name: "M4MinerWidget", targets: ["M4MinerWidget"]),
    ],
    targets: [
        .executableTarget(
            name: "M4MinerWidget",
            path: "Sources/M4MinerWidget"
        ),
    ]
)
