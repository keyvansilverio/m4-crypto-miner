import Foundation

struct StatusResponse: Codable, Sendable {
    let snapshot: SnapshotPayload?
    let ledgerSummary: LedgerSummary?
    let recentPayouts: [PayoutEvent]?

    enum CodingKeys: String, CodingKey {
        case snapshot
        case ledgerSummary = "ledger_summary"
        case recentPayouts = "recent_payouts"
    }
}

struct SnapshotPayload: Codable, Sendable {
    let worker: String?
    let thermalState: String?
    let miner: MinerPayload?
    let hardware: HardwarePayload?
    let pool: PoolPayload?

    enum CodingKeys: String, CodingKey {
        case worker
        case thermalState = "thermal_state"
        case miner
        case hardware
        case pool
    }
}

struct MinerPayload: Codable, Sendable {
    let running: Bool?
    let paused: Bool?
    let hashrateHs: Double?
    let acceptedShares: Int?
    let rejectedShares: Int?
    let threads: Int?
    let algorithm: String?

    enum CodingKeys: String, CodingKey {
        case running
        case paused
        case hashrateHs = "hashrate_hs"
        case acceptedShares = "accepted_shares"
        case rejectedShares = "rejected_shares"
        case threads
        case algorithm
    }
}

struct HardwarePayload: Codable, Sendable {
    let cpuTempC: Double?
    let gpuTempC: Double?
    let socTempC: Double?
    let packagePowerWatts: Double?
    let thermalThrottling: Bool?

    enum CodingKeys: String, CodingKey {
        case cpuTempC = "cpu_temp_c"
        case gpuTempC = "gpu_temp_c"
        case socTempC = "soc_temp_c"
        case packagePowerWatts = "package_power_watts"
        case thermalThrottling = "thermal_throttling"
    }
}

struct PoolPayload: Codable, Sendable {
    let provider: String?
    let coin: String?
    let network: String?
    let reportedHashrateHs: Double?
    let effectiveHashrateHs: Double?
    let unpaidBalance: Double?
    let payoutThreshold: Double?
    let payoutProgressPct: Double?
    let workersOnline: Int?
    let rewarded24h: Double?
    let autoPay: Bool?
    let miningFeePct: Double?
    let dashboardUrl: String?

    enum CodingKeys: String, CodingKey {
        case provider
        case coin
        case network
        case reportedHashrateHs = "reported_hashrate_hs"
        case effectiveHashrateHs = "effective_hashrate_hs"
        case unpaidBalance = "unpaid_balance"
        case payoutThreshold = "payout_threshold"
        case payoutProgressPct = "payout_progress_pct"
        case workersOnline = "workers_online"
        case rewarded24h = "rewarded_24h"
        case autoPay = "auto_pay"
        case miningFeePct = "mining_fee_pct"
        case dashboardUrl = "dashboard_url"
    }
}

struct LedgerSummary: Codable, Sendable {
    let telemetrySamples: Int?

    enum CodingKeys: String, CodingKey {
        case telemetrySamples = "telemetry_samples"
    }
}

struct PayoutEvent: Codable, Sendable, Identifiable {
    let id: Int?
    let txid: String?
    let coin: String?
    let network: String?
    let amount: Double?
    let status: String?
}

struct HistoryResponse: Codable, Sendable {
    let samples: [TelemetrySample]
}

struct TelemetrySample: Codable, Sendable, Identifiable {
    let id: Int?
    let recordedAt: Double?
    let hashrateHs: Double?
    let cpuTempC: Double?
    let packagePowerWatts: Double?

    enum CodingKeys: String, CodingKey {
        case id
        case recordedAt = "recorded_at"
        case hashrateHs = "hashrate_hs"
        case cpuTempC = "cpu_temp_c"
        case packagePowerWatts = "package_power_watts"
    }
}
