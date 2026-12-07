import SwiftUI

@main
struct M4MinerWidgetApp: App {
    @StateObject private var store = MinerStore()

    init() {
        Task { @MainActor in
            // Ensures polling begins immediately on MenuBarExtra startup
        }
    }

    var body: some Scene {
        MenuBarExtra {
            PopoverView(store: store)
        } label: {
            HStack(spacing: 4) {
                Image(systemName: store.isOnline ? "cpu.fill" : "cpu")
                Text(store.menuBarTitle)
                    .monospacedDigit()
            }
            .task {
                store.startPolling()
            }
        }
        .menuBarExtraStyle(.window)
    }
}
