import AppKit
import SwiftUI

struct PopoverView: View {
    @ObservedObject var store: MinerStore
    @State private var showEndpointConfig = false

    private var statusColor: Color {
        guard store.isOnline else { return Color.gray }
        let thermal = store.status?.snapshot?.thermalState ?? ""
        if thermal == "PAUSED" { return Color.red }
        if thermal == "THROTTLED" { return Color.orange }
        if store.isMinerRunning { return Color(red: 0.20, green: 0.83, blue: 0.60) }
        return Color.yellow
    }

    private var statusBadgeText: String {
        guard store.isOnline else { return "OFFLINE" }
        if store.isPaused { return "PAUSADO" }
        return store.status?.snapshot?.thermalState ?? (store.isMinerRunning ? "ATIVO" : "PARADO")
    }

    var body: some View {
        ZStack {
            // Subtle dark obsidian + bottom-right blue glow matching reference popover
            LinearGradient(
                colors: [
                    Color(red: 0.06, green: 0.07, blue: 0.10),
                    Color(red: 0.05, green: 0.08, blue: 0.16),
                ],
                startPoint: .topLeading,
                endPoint: .bottomTrailing
            )
            RadialGradient(
                colors: [
                    Color(red: 0.12, green: 0.25, blue: 0.55).opacity(0.32),
                    Color.clear,
                ],
                center: .bottomTrailing,
                startRadius: 10,
                endRadius: 280
            )

            VStack(spacing: 14) {
                headerRow
                heroHashrateCard
                vitalsRow
                payoutCard
                if let err = store.errorMessage {
                    Text(err)
                        .font(.caption)
                        .foregroundStyle(Color.orange)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                actionPills
                if showEndpointConfig {
                    endpointDrawer
                }
            }
            .padding(16)
        }
        .frame(width: 356)
        .onAppear {
            store.startPolling()
            Task { await store.refresh() }
        }
    }

    private var headerRow: some View {
        HStack(spacing: 8) {
            Circle()
                .fill(statusColor)
                .frame(width: 8, height: 8)
            Text(store.status?.snapshot?.worker ?? "mac-mini-m4")
                .font(.system(size: 13, weight: .semibold))
                .foregroundStyle(.white)
            Text(statusBadgeText)
                .font(.system(size: 10, weight: .bold))
                .padding(.horizontal, 8)
                .padding(.vertical, 3)
                .background(statusColor.opacity(0.18), in: Capsule())
                .foregroundStyle(statusColor)
            Spacer()
            Button {
                Task { await store.refresh() }
            } label: {
                Image(systemName: "arrow.clockwise")
                    .font(.system(size: 12, weight: .medium))
            }
            .buttonStyle(.plain)
            .foregroundStyle(Color.white.opacity(0.75))

            Button {
                NSApplication.shared.terminate(nil)
            } label: {
                Image(systemName: "xmark")
                    .font(.system(size: 12, weight: .medium))
            }
            .buttonStyle(.plain)
            .foregroundStyle(Color.white.opacity(0.75))
        }
    }

    private var heroHashrateCard: some View {
        let hs = store.status?.snapshot?.miner?.hashrateHs ?? 0
        let threads = store.status?.snapshot?.miner?.threads ?? 0
        let watts = store.status?.snapshot?.hardware?.packagePowerWatts
        let eff = (watts ?? 0) > 0 ? hs / (watts ?? 1) : 0

        return VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .firstTextBaseline) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("HASHRATE RANDOMX")
                        .font(.system(size: 10, weight: .semibold))
                        .foregroundStyle(Color.white.opacity(0.55))
                    Text(String(format: "%.0f H/s", hs))
                        .font(.system(size: 26, weight: .bold, design: .rounded))
                        .foregroundStyle(.white)
                }
                Spacer()
                VStack(alignment: .trailing, spacing: 2) {
                    Text("\(threads) Threads")
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(Color(red: 0.22, green: 0.74, blue: 0.97))
                    Text(eff > 0 ? String(format: "%.1f H/s/W", eff) : "-- H/s/W")
                        .font(.system(size: 11))
                        .foregroundStyle(Color.white.opacity(0.65))
                }
            }
            sparklineView
                .frame(height: 46)
        }
        .padding(14)
        .background(Color.white.opacity(0.06), in: RoundedRectangle(cornerRadius: 16))
        .overlay(
            RoundedRectangle(cornerRadius: 16)
                .stroke(Color.white.opacity(0.08), lineWidth: 1)
        )
    }

    private var sparklineView: some View {
        let values = store.history.compactMap(\.hashrateHs)
        return Canvas { context, size in
            guard values.count >= 2 else {
                var emptyPath = Path()
                emptyPath.move(to: CGPoint(x: 0, y: size.height * 0.65))
                emptyPath.addLine(to: CGPoint(x: size.width, y: size.height * 0.65))
                context.stroke(
                    emptyPath,
                    with: .color(Color.white.opacity(0.18)),
                    style: StrokeStyle(lineWidth: 1.2, dash: [4, 4])
                )
                return
            }

            let minVal = max(0, (values.min() ?? 0) * 0.85)
            let maxVal = max(minVal + 10, (values.max() ?? 100) * 1.05)
            let span = maxVal - minVal

            var line = Path()
            for (idx, val) in values.enumerated() {
                let x = size.width * CGFloat(idx) / CGFloat(values.count - 1)
                let norm = CGFloat((val - minVal) / span)
                let y = size.height - (norm * (size.height - 6) + 3)
                if idx == 0 {
                    line.move(to: CGPoint(x: x, y: y))
                } else {
                    line.addLine(to: CGPoint(x: x, y: y))
                }
            }
            context.stroke(
                line,
                with: .color(Color(red: 0.20, green: 0.83, blue: 0.60)),
                style: StrokeStyle(lineWidth: 2, lineCap: .round, lineJoin: .round)
            )
        }
    }

    private var vitalsRow: some View {
        let hw = store.status?.snapshot?.hardware
        let miner = store.status?.snapshot?.miner
        let temp = hw?.cpuTempC ?? hw?.socTempC
        let watts = hw?.packagePowerWatts
        let okShares = miner?.acceptedShares ?? 0
        let rejShares = miner?.rejectedShares ?? 0

        return HStack(spacing: 8) {
            vitalPill(
                icon: "thermometer.medium",
                title: "SoC Temp",
                value: temp.map { String(format: "%.1f °C", $0) } ?? "N/A"
            )
            vitalPill(
                icon: "bolt.fill",
                title: "Consumo",
                value: watts.map { String(format: "%.1f W", $0) } ?? "N/A"
            )
            vitalPill(
                icon: "checkmark.shield",
                title: "Shares",
                value: "\(okShares)/\(rejShares)"
            )
        }
    }

    private func vitalPill(icon: String, title: String, value: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Label(title, systemImage: icon)
                .font(.system(size: 10, weight: .medium))
                .foregroundStyle(Color.white.opacity(0.60))
                .lineLimit(1)
            Text(value)
                .font(.system(size: 13, weight: .bold))
                .foregroundStyle(.white)
                .lineLimit(1)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(10)
        .background(Color.white.opacity(0.06), in: RoundedRectangle(cornerRadius: 12))
    }

    private var payoutCard: some View {
        let pool = store.status?.snapshot?.pool
        let coin = pool?.coin ?? "SOL"
        let unpaid = pool?.unpaidBalance ?? 0
        let thresh = pool?.payoutThreshold ?? 0.05
        let pct = pool?.payoutProgressPct ?? (thresh > 0 ? min(100, (unpaid / thresh) * 100) : 0)
        let poolCalc = pool?.effectiveHashrateHs ?? 0
        let workersOnline = pool?.workersOnline ?? 0
        let rew24 = pool?.rewarded24h ?? 0
        let autoPay = pool?.autoPay
        let lastPayout = store.status?.recentPayouts?.first

        return VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text("UNMINEABLE -> BINANCE (\(coin))")
                    .font(.system(size: 10, weight: .semibold))
                    .foregroundStyle(Color.white.opacity(0.55))
                Spacer()
                if let autoPay {
                    Text(autoPay ? "AUTO-PAY" : "MANUAL")
                        .font(.system(size: 9, weight: .bold))
                        .padding(.horizontal, 6)
                        .padding(.vertical, 2)
                        .background(Color.white.opacity(0.08), in: Capsule())
                        .foregroundStyle(Color.white.opacity(0.75))
                }
                Text(String(format: "%.1f%%", pct))
                    .font(.system(size: 11, weight: .bold))
                    .foregroundStyle(Color(red: 0.20, green: 0.83, blue: 0.60))
            }
            Text(String(format: "%.8f / %.4f %@", unpaid, thresh, coin))
                .font(.system(size: 14, weight: .bold))
                .foregroundStyle(.white)

            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule().fill(Color.white.opacity(0.10))
                    Capsule()
                        .fill(
                            LinearGradient(
                                colors: [
                                    Color(red: 0.22, green: 0.74, blue: 0.97),
                                    Color(red: 0.20, green: 0.83, blue: 0.60),
                                ],
                                startPoint: .leading,
                                endPoint: .trailing
                            )
                        )
                        .frame(width: geo.size.width * CGFloat(max(0, min(100, pct)) / 100.0))
                }
            }
            .frame(height: 6)

            Text(
                String(
                    format: "Pool: %.0f H/s · %d worker(s) · 24h: %.6f %@",
                    poolCalc,
                    workersOnline,
                    rew24,
                    coin
                )
            )
            .font(.system(size: 11))
            .foregroundStyle(Color.white.opacity(0.68))
            .lineLimit(1)

            if let payout = lastPayout {
                Text(
                    String(
                        format: "Último payout: %.5f %@ (%@)",
                        payout.amount ?? 0,
                        payout.coin ?? coin,
                        payout.status ?? "sent"
                    )
                )
                .font(.system(size: 11))
                .foregroundStyle(Color.white.opacity(0.65))
                .lineLimit(1)
            }
        }
        .padding(12)
        .background(Color.white.opacity(0.06), in: RoundedRectangle(cornerRadius: 14))
    }

    private var actionPills: some View {
        VStack(spacing: 8) {
            pillButton(
                icon: store.isPaused ? "play.fill" : "pause.fill",
                title: store.isPaused ? "Retomar mineração" : "Pausar mineração"
            ) {
                Task { await store.togglePauseResume() }
            }
            .disabled(!store.isOnline || store.isSendingControl)

            pillButton(
                icon: "chart.xyaxis.line",
                title: "Abrir dashboard completo"
            ) {
                if let url = URL(string: store.normalizedBaseURL) {
                    NSWorkspace.shared.open(url)
                }
            }

            if let rawPoolURL = store.status?.snapshot?.pool?.dashboardUrl,
               rawPoolURL.hasPrefix("https://"),
               let poolURL = URL(string: rawPoolURL)
            {
                pillButton(
                    icon: "safari",
                    title: "Abrir no unMineable"
                ) {
                    NSWorkspace.shared.open(poolURL)
                }
            }

            pillButton(
                icon: "slider.horizontal.3",
                title: showEndpointConfig ? "Ocultar endpoint" : "Configurar endpoint"
            ) {
                withAnimation(.easeInOut(duration: 0.15)) {
                    showEndpointConfig.toggle()
                }
            }
        }
    }

    private func pillButton(
        icon: String,
        title: String,
        action: @escaping () -> Void
    ) -> some View {
        Button(action: action) {
            HStack(spacing: 10) {
                Image(systemName: icon)
                    .font(.system(size: 13, weight: .medium))
                    .frame(width: 18)
                Text(title)
                    .font(.system(size: 13, weight: .medium))
                Spacer()
            }
            .foregroundStyle(.white.opacity(0.92))
            .padding(.horizontal, 14)
            .padding(.vertical, 10)
            .background(Color.white.opacity(0.09), in: Capsule())
        }
        .buttonStyle(.plain)
    }

    private var endpointDrawer: some View {
        VStack(alignment: .leading, spacing: 8) {
            TextField("URL do Dashboard (ex: http://127.0.0.1:8765)", text: $store.endpointURL)
                .textFieldStyle(.roundedBorder)
                .font(.caption)
            SecureField("Bearer Token (opcional se já no Keychain)", text: $store.manualToken)
                .textFieldStyle(.roundedBorder)
                .font(.caption)
        }
        .padding(10)
        .background(Color.black.opacity(0.35), in: RoundedRectangle(cornerRadius: 12))
    }
}
