import Foundation
import SwiftUI

@MainActor
final class MinerStore: ObservableObject {
    @AppStorage("m4miner.endpoint") var endpointURL: String = "http://127.0.0.1:8765"
    @AppStorage("m4miner.manualToken") var manualToken: String = ""

    @Published var status: StatusResponse?
    @Published var history: [TelemetrySample] = []
    @Published var isOnline: Bool = false
    @Published var lastUpdated: Date?
    @Published var errorMessage: String?
    @Published var isSendingControl: Bool = false

    private var timerTask: Task<Void, Never>?
    private let session: URLSession

    init() {
        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = 4.0
        cfg.timeoutIntervalForResource = 6.0
        self.session = URLSession(configuration: cfg)
    }

    func startPolling() {
        guard timerTask == nil else { return }
        timerTask = Task { [weak self] in
            while let self, !Task.isCancelled {
                await self.refresh()
                try? await Task.sleep(for: .seconds(5))
            }
        }
    }

    func stopPolling() {
        timerTask?.cancel()
        timerTask = nil
    }

    var normalizedBaseURL: String {
        endpointURL.trimmingCharacters(in: .whitespacesAndNewlines)
            .trimmingCharacters(in: CharacterSet(charactersIn: "/"))
    }

    var isMinerRunning: Bool {
        let miner = status?.snapshot?.miner
        return (miner?.running ?? false) && !(miner?.paused ?? false)
    }

    var isPaused: Bool {
        status?.snapshot?.miner?.paused ?? false
    }

    var menuBarTitle: String {
        guard isOnline, let snap = status?.snapshot else {
            return "M4 · Offline"
        }
        let hs = snap.miner?.hashrateHs ?? 0
        let khs = hs >= 1000 ? String(format: "%.1fk", hs / 1000.0) : String(format: "%.0f", hs)
        if let temp = snap.hardware?.cpuTempC ?? snap.hardware?.socTempC {
            return String(format: "%@ · %.0f°C", khs, temp)
        }
        return "\(khs) H/s"
    }

    func refresh() async {
        guard let statusURL = URL(string: "\(normalizedBaseURL)/api/v1/status"),
              let historyURL = URL(string: "\(normalizedBaseURL)/api/v1/history?limit=36")
        else {
            isOnline = false
            errorMessage = "URL inválida"
            return
        }

        do {
            async let statusFetch = session.data(from: statusURL)
            async let historyFetch = session.data(from: historyURL)
            let (sData, sResp) = try await statusFetch
            let (hData, hResp) = try await historyFetch

            guard let sHTTP = sResp as? HTTPURLResponse, sHTTP.statusCode == 200 else {
                isOnline = false
                errorMessage = "API indisponível"
                return
            }

            let decoder = JSONDecoder()
            self.status = try decoder.decode(StatusResponse.self, from: sData)
            if let hHTTP = hResp as? HTTPURLResponse, hHTTP.statusCode == 200,
               let decodedHistory = try? decoder.decode(HistoryResponse.self, from: hData)
            {
                self.history = decodedHistory.samples
            }
            self.isOnline = true
            self.lastUpdated = Date()
            self.errorMessage = nil
        } catch {
            self.isOnline = false
            self.errorMessage = "Orquestrador offline"
        }
    }

    func togglePauseResume() async {
        let action = isPaused ? "resume" : "pause"
        guard let url = URL(string: "\(normalizedBaseURL)/api/v1/control/\(action)") else {
            errorMessage = "URL inválida"
            return
        }
        let token = KeychainHelper.readToken() ?? manualToken.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !token.isEmpty else {
            errorMessage = "Defina CONTROL_PLANE_TOKEN no Keychain ou abaixo"
            return
        }

        isSendingControl = true
        defer { isSendingControl = false }

        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")

        do {
            let (_, resp) = try await session.data(for: req)
            if let http = resp as? HTTPURLResponse, http.statusCode == 200 {
                errorMessage = nil
                await refresh()
            } else if let http = resp as? HTTPURLResponse {
                errorMessage = "Erro HTTP \(http.statusCode)"
            }
        } catch {
            errorMessage = "Falha ao enviar comando"
        }
    }
}
