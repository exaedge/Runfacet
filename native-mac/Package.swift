// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "AgentUsageInsightsMenuBar",
    platforms: [.macOS("15.0")],
    products: [.executable(name: "AgentUsageInsightsMenuBar", targets: ["AgentUsageInsightsMenuBar"])],
    targets: [
        .executableTarget(name: "AgentUsageInsightsMenuBar"),
        .testTarget(name: "AgentUsageInsightsMenuBarTests", dependencies: ["AgentUsageInsightsMenuBar"])
    ]
)
