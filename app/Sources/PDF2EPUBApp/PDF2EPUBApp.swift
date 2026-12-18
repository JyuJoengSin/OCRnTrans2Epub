import SwiftUI

@main
struct PDF2EPUBApp: App {
    var body: some Scene {
        WindowGroup {
            ContentView()
        }
        .windowResizability(.contentMinSize)
        .defaultSize(width: 820, height: 660)
    }
}
