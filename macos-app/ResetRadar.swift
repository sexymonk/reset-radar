// ResetRadar — Minimalist Native macOS Menu Bar & Standalone App
// Talks strictly to local HTTP backend (default http://127.0.0.1:18790, overridable via RESET_RADAR_URL).

import AppKit
import SwiftUI

// MARK: - Models

struct DashboardPayload: Codable {
    let meta: MetaInfo
    let summary: SummaryInfo
    let sections: SectionsPayload
    let all_windows: [QuotaWindowItem]
    let sources: [SourceItem]
    let notifications: [NotificationItem]
}

struct MetaInfo: Codable {
    let version: String
    let now_utc: String
    let now_shanghai: String
    let refresh_interval_seconds: Int
    let last_run: LastRunInfo?
}

struct LastRunInfo: Codable {
    let run_id: String?
    let finished_at_shanghai: String?
}

struct SummaryInfo: Codable {
    let total_windows: Int
    let upcoming_count: Int
    let announced_unconfirmed_count: Int
    let confirmed_count: Int
    let conflict_count: Int
    let failure_count: Int
    let color_counts: [String: Int]
}

struct SectionsPayload: Codable {
    let upcoming: [QuotaWindowItem]
    let announced_unconfirmed: AnnouncedUnconfirmedSection
    let confirmed_reset: ConfirmedResetSection
    let conflicts_and_failures: ConflictsFailuresSection
}

struct AnnouncedUnconfirmedSection: Codable {
    let announcements: [AnnouncementItem]
    let unconfirmed_windows: [QuotaWindowItem]
}

struct ConfirmedResetSection: Codable {
    let windows: [QuotaWindowItem]
    let announcements: [AnnouncementItem]
}

struct ConflictsFailuresSection: Codable {
    let conflicts: [ConflictItem]
    let failed_windows: [QuotaWindowItem]
    let failed_sources: [SourceItem]
}

struct QuotaWindowItem: Codable, Identifiable {
    var id: String { window_id }
    let window_id: String
    let agent: String
    let account_id: String
    let account_masked: String
    let plan: String?
    let model_group: String
    let quota_type: String
    let quota_type_label: String
    let remaining_pct: Double?
    let display_value: String?
    let disabled: Int
    let last_read_at_shanghai: String?
    let official_reset_at_shanghai: String?
    let x_announced_reset_at_shanghai: String?
    let predicted_reset_at_shanghai: String?
    let primary_reset_shanghai: String?
    let original_timezone: String?
    let source_name: String
    let source_url: String?
    let credibility: String
    let read_status: String
    let read_error: String?
    let last_quota_delta: String?
    let notified: Bool
    let actual_reset_confirmed_bool: Bool
    let quota_recovered_after_reset_bool: Bool
    let has_conflict_bool: Bool
    let conflict_summary: String?
    let seconds_to_reset: Double?
    let color: String
    let color_label: String
    let evidence_id: String?
    let notes: String?
}

struct AnnouncementItem: Codable, Identifiable {
    var id: String { announcement_id }
    let announcement_id: String
    let agent: String
    let author: String
    let text: String
    let source_name: String
    let source_url: String?
    let published_at_shanghai: String?
    let time_kind_label: String
    let announced_reset_at_shanghai: String?
    let credibility: String
    let status: String
    let color: String
    let evidence_id: String?
}

struct ConflictItem: Codable, Identifiable {
    var id: String { conflict_id }
    let conflict_id: String
    let agent: String
    let account_masked: String
    let window_a_label: String
    let window_a_reset_shanghai: String?
    let window_b_label: String
    let window_b_reset_shanghai: String?
    let diff_hours: Double?
    let explanation: String
    let evidence_id: String?
}

struct SourceItem: Codable, Identifiable {
    var id: String { source_id }
    let source_id: String
    let source_name: String
    let priority: Int
    let agent: String
    let status: String
    let last_error: String?
}

struct NotificationItem: Codable, Identifiable {
    let id: Int
    let trigger_type: String
    let agent: String
    let account_masked: String
    let title: String
    let body: String
    let delivered: Int
    let sent_at_shanghai: String?
}

struct ToastAlert: Identifiable {
    let id = UUID()
    let accent: String
    let badge: String
    let title: String
    let subtitle: String
    let detail: String
}

// MARK: - Helpers

func semanticColor(_ code: String) -> Color {
    switch code {
    case "red": return Color(nsColor: .systemRed)
    case "orange": return Color(nsColor: .systemOrange)
    case "yellow": return Color(nsColor: .systemYellow)
    case "green": return Color(nsColor: .systemGreen)
    case "purple": return Color(nsColor: .systemPurple)
    case "gray": return Color(nsColor: .systemGray)
    default: return Color.secondary
    }
}

func nsSemanticColor(_ code: String) -> NSColor {
    switch code {
    case "red": return .systemRed
    case "orange": return .systemOrange
    case "yellow": return .systemYellow
    case "green": return .systemGreen
    case "purple": return .systemPurple
    case "gray": return .systemGray
    default: return .secondaryLabelColor
    }
}

func shortAgent(_ agent: String) -> String {
    switch agent {
    case "Antigravity": return "AGY"
    case "Gemini Web": return "Gemini"
    case "Grok Bot": return "Grok"
    default: return agent
    }
}

func extractAlias(_ masked: String) -> String {
    if let l = masked.lastIndex(of: "("), let r = masked.lastIndex(of: ")"), l < r {
        return String(masked[masked.index(after: l)..<r])
    }
    return masked
}

func conciseRowTitle(_ w: QuotaWindowItem) -> String {
    let alias = extractAlias(w.account_masked)
    switch w.agent {
    case "Antigravity":
        let grp = w.model_group.lowercased().contains("gemini") ? "Gemini" : "Claude/GPT"
        return "AGY · \(alias) · \(grp)"
    case "Codex":
        let tag = alias.replacingOccurrences(of: "Codex-", with: "")
        return "Codex · \(tag)"
    case "Gemini Web":
        return "Gemini Web · \(alias)"
    case "Grok Bot":
        return "Grok Bot"
    case "Cursor":
        return "Cursor · \(w.plan ?? "Cycle")"
    default:
        return "\(w.agent) · \(alias)"
    }
}

func conciseSubLabel(_ w: QuotaWindowItem) -> String? {
    if let err = w.read_error { return err }
    if w.agent == "Cursor", let n = w.notes, !n.isEmpty { return n }
    if w.agent == "Codex", let n = w.notes, n.contains("重置券") { return "含官方手动重置券" }
    return nil
}

func shortCountdown(_ seconds: Double?) -> String {
    guard let s = seconds else { return "—" }
    if s < 0 { return "已到点" }
    let total = Int(s)
    let days = total / 86400
    let hours = (total % 86400) / 3600
    let mins = (total % 3600) / 60
    if days > 0 { return "\(days)d \(hours)h" }
    if hours > 0 { return "\(hours)h \(mins)m" }
    return "\(max(1, mins))m"
}

func shortDateTime(_ sh: String?) -> String {
    guard let s = sh, s.count >= 16 else { return "—" }
    let start = s.index(s.startIndex, offsetBy: 5)
    let end = s.index(s.startIndex, offsetBy: 16)
    return String(s[start..<end])
}

func shortClock(_ sh: String?) -> String {
    guard let s = sh, s.count >= 16 else { return "—" }
    let start = s.index(s.startIndex, offsetBy: 11)
    let end = s.index(s.startIndex, offsetBy: 16)
    return String(s[start..<end])
}

func primaryDisplayScreen() -> NSScreen {
    if let first = NSScreen.screens.first { return first }
    return NSScreen.main ?? NSScreen.screens[0]
}

// MARK: - Store

@MainActor
final class RadarStore: ObservableObject {
    @Published var data: DashboardPayload?
    @Published var isRefreshing = false
    @Published var isOffline = false
    @Published var lastError: String?
    @Published var expandedWindowId: String? = nil
    @Published var showSourceDrawer = false
    @Published var evidenceTitle: String = ""
    @Published var evidenceText: String? = nil

    private let baseURL: String = {
        let raw = ProcessInfo.processInfo.environment["RESET_RADAR_URL"] ?? "http://127.0.0.1:18790"
        return raw.hasSuffix("/") ? String(raw.dropLast()) : raw
    }()
    private var timer: Timer?
    private var seenNotifIds: Set<Int> = []
    private var initializedNotifs = false
    var onStatusChange: ((DashboardPayload?) -> Void)?
    var onAlertToast: ((ToastAlert) -> Void)?

    func startPolling() {
        fetchDashboard()
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: 20.0, repeats: true) { [weak self] _ in
            Task { @MainActor in self?.fetchDashboard() }
        }
    }

    func fetchDashboard() {
        guard let url = URL(string: "\(baseURL)/api/dashboard") else { return }
        var req = URLRequest(url: url)
        req.timeoutInterval = 8
        URLSession.shared.dataTask(with: req) { [weak self] bytes, resp, err in
            Task { @MainActor in
                guard let self else { return }
                if let err = err {
                    self.isOffline = true
                    self.lastError = err.localizedDescription
                    self.onStatusChange?(nil)
                    return
                }
                guard let bytes = bytes, let http = resp as? HTTPURLResponse, http.statusCode == 200 else {
                    self.isOffline = true
                    self.onStatusChange?(nil)
                    return
                }
                do {
                    let decoded = try JSONDecoder().decode(DashboardPayload.self, from: bytes)
                    self.isOffline = false
                    self.lastError = nil
                    self.detectNewAlerts(decoded)
                    self.data = decoded
                    self.onStatusChange?(decoded)
                } catch {
                    self.lastError = error.localizedDescription
                }
            }
        }.resume()
    }

    private func detectNewAlerts(_ payload: DashboardPayload) {
        let notifs = payload.notifications
        if !initializedNotifs {
            seenNotifIds = Set(notifs.map { $0.id })
            initializedNotifs = true
            return
        }
        for n in notifs.filter({ !seenNotifIds.contains($0.id) }).sorted(by: { $0.id < $1.id }) {
            seenNotifIds.insert(n.id)
            let accent: String
            let badge: String
            switch n.trigger_type {
            case "confirmed_reset": accent = "green"; badge = "已重置"
            case "time_conflict": accent = "purple"; badge = "时间冲突"
            case "countdown_1h": accent = "red"; badge = "1小时内"
            case "countdown_6h": accent = "orange"; badge = "6小时内"
            case "countdown_24h": accent = "yellow"; badge = "24小时内"
            case "announced_high": accent = "purple"; badge = "重置消息"
            case "unconfirmed_reset": accent = "gray"; badge = "未确认"
            default: accent = "green"; badge = "提醒"
            }
            onAlertToast?(ToastAlert(
                accent: accent, badge: badge, title: n.title,
                subtitle: "\(n.agent) · \(extractAlias(n.account_masked))", detail: n.body
            ))
        }
    }

    func refreshAllNow() {
        guard !isRefreshing, let url = URL(string: "\(baseURL)/api/refresh") else { return }
        isRefreshing = true
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = "{}".data(using: .utf8)
        req.timeoutInterval = 120
        URLSession.shared.dataTask(with: req) { [weak self] _, _, _ in
            Task { @MainActor in
                self?.isRefreshing = false
                self?.fetchDashboard()
            }
        }.resume()
    }

    func cleanupCompleted() {
        guard let url = URL(string: "\(baseURL)/api/cleanup-completed") else { return }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.timeoutInterval = 15
        URLSession.shared.dataTask(with: req) { [weak self] _, _, _ in
            Task { @MainActor in self?.fetchDashboard() }
        }.resume()
    }

    func sendTestNotification() {
        guard let url = URL(string: "\(baseURL)/api/test-notification") else { return }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.timeoutInterval = 15
        URLSession.shared.dataTask(with: req) { [weak self] _, _, _ in
            Task { @MainActor in
                self?.onAlertToast?(ToastAlert(
                    accent: "green", badge: "ResetRadar",
                    title: "订阅重置雷达已就绪",
                    subtitle: "周额度临界或新重置公告将即时弹窗",
                    detail: "已连接本地监控服务与社区 PM 重置追踪源。"
                ))
                self?.fetchDashboard()
            }
        }.resume()
    }

    func loadEvidence(id: String, title: String) {
        guard let url = URL(string: "\(baseURL)/api/evidence/\(id)") else { return }
        evidenceTitle = title
        evidenceText = "加载中..."
        URLSession.shared.dataTask(with: url) { [weak self] bytes, _, err in
            Task { @MainActor in
                guard let self else { return }
                if let err = err { self.evidenceText = err.localizedDescription; return }
                guard let bytes = bytes,
                      let obj = try? JSONSerialization.jsonObject(with: bytes),
                      let pretty = try? JSONSerialization.data(withJSONObject: obj, options: [.prettyPrinted, .sortedKeys]),
                      let text = String(data: pretty, encoding: .utf8) else {
                    self.evidenceText = "无法解析"
                    return
                }
                self.evidenceText = text
            }
        }.resume()
    }
}

// MARK: - Floating Toast Banner

struct ToastBannerView: View {
    let alert: ToastAlert
    let onOpen: () -> Void
    let onDismiss: () -> Void

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            Circle().fill(semanticColor(alert.accent)).frame(width: 8, height: 8).padding(.top, 5)
            VStack(alignment: .leading, spacing: 3) {
                HStack {
                    Text(alert.badge).font(.system(size: 10.5, weight: .semibold)).foregroundStyle(semanticColor(alert.accent))
                    Spacer()
                    Button(action: onDismiss) {
                        Image(systemName: "xmark").font(.system(size: 10)).foregroundStyle(.secondary)
                    }.buttonStyle(.plain)
                }
                Text(alert.title).font(.system(size: 13, weight: .semibold)).lineLimit(1)
                Text(alert.detail).font(.system(size: 11.5)).foregroundStyle(.secondary).lineLimit(2)
            }
        }
        .padding(12)
        .frame(width: 336)
        .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 13, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 13, style: .continuous).strokeBorder(semanticColor(alert.accent).opacity(0.32), lineWidth: 1))
        .shadow(color: .black.opacity(0.2), radius: 14, y: 5)
        .contentShape(Rectangle())
        .onTapGesture(perform: onOpen)
    }
}

@MainActor
final class ToastWindowController {
    private var panel: NSPanel?
    private var hideTask: DispatchWorkItem?

    func show(_ alert: ToastAlert, onOpen: @escaping () -> Void) {
        hideTask?.cancel()
        panel?.orderOut(nil)
        let host = NSHostingController(
            rootView: ToastBannerView(
                alert: alert,
                onOpen: { [weak self] in self?.dismiss(); onOpen() },
                onDismiss: { [weak self] in self?.dismiss() }
            ).padding(8)
        )
        let size = NSSize(width: 352, height: 112)
        let p = NSPanel(contentRect: NSRect(origin: .zero, size: size), styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        p.isFloatingPanel = true
        p.level = .statusBar
        p.backgroundColor = .clear
        p.isOpaque = false
        p.hasShadow = false
        p.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .transient]
        p.contentViewController = host
        let vf = primaryDisplayScreen().visibleFrame
        p.setFrameOrigin(NSPoint(x: vf.maxX - size.width - 14, y: vf.maxY - size.height - 10))
        p.orderFrontRegardless()
        self.panel = p
        let item = DispatchWorkItem { [weak self] in self?.dismiss() }
        hideTask = item
        DispatchQueue.main.asyncAfter(deadline: .now() + 6.5, execute: item)
    }

    func dismiss() {
        hideTask?.cancel()
        panel?.orderOut(nil)
        panel = nil
    }
}

// MARK: - Single-Screen Minimalist UI

struct RadarRootView: View {
    @ObservedObject var store: RadarStore
    let isPopover: Bool
    let onOpenWindow: () -> Void
    let onQuit: () -> Void

    var body: some View {
        VStack(spacing: 0) {
            topBar
            Divider().opacity(0.35)
            if store.isOffline {
                offlineView
            } else if let data = store.data {
                ScrollView {
                    VStack(alignment: .leading, spacing: 14) {
                        resetNewsSection(data)
                        weeklyQuotaSection(data)
                    }
                    .padding(.horizontal, 14)
                    .padding(.vertical, 12)
                }
                Divider().opacity(0.3)
                bottomBar(data)
            } else {
                Spacer()
                ProgressView().controlSize(.small)
                Spacer()
            }
        }
        .frame(width: isPopover ? 372 : nil, height: isPopover ? 510 : nil)
        .frame(minWidth: isPopover ? 372 : 420, idealWidth: isPopover ? 372 : 460, minHeight: isPopover ? 510 : 540, idealHeight: isPopover ? 510 : 580)
        .sheet(isPresented: Binding(get: { store.evidenceText != nil }, set: { if !$0 { store.evidenceText = nil } })) {
            evidenceSheet
        }
        .sheet(isPresented: $store.showSourceDrawer) {
            sourceStatusSheet
        }
    }

    private var topBar: some View {
        HStack(spacing: 8) {
            Text("ResetRadar").font(.system(size: 13.5, weight: .semibold))
            if let t = store.data?.meta.last_run?.finished_at_shanghai {
                Text(shortClock(t)).font(.system(size: 11, design: .monospaced)).foregroundStyle(.tertiary)
            }
            Spacer()
            iconBtn(store.isRefreshing ? nil : "arrow.clockwise", help: "刷新全部来源") { store.refreshAllNow() }
            iconBtn("checkmark.circle", help: "清理已重置记录") { store.cleanupCompleted() }
            iconBtn("bell.badge", help: "测试提醒弹窗") { store.sendTestNotification() }
            if isPopover { iconBtn("macwindow", help: "独立窗口") { onOpenWindow() } }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 9)
    }

    private func iconBtn(_ systemName: String?, help: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Group {
                if let name = systemName {
                    Image(systemName: name).font(.system(size: 12, weight: .medium))
                } else {
                    ProgressView().controlSize(.small).scaleEffect(0.65)
                }
            }
            .foregroundStyle(.secondary)
            .frame(width: 24, height: 24)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help(help)
    }

    @ViewBuilder
    private func resetNewsSection(_ data: DashboardPayload) -> some View {
        let highAnns = data.sections.announced_unconfirmed.announcements.filter { $0.credibility == "official" || $0.credibility == "high" }
        let confs = data.sections.conflicts_and_failures.conflicts
        let confirmed = data.sections.confirmed_reset.windows

        VStack(alignment: .leading, spacing: 7) {
            Text("重置消息").font(.system(size: 11, weight: .semibold)).foregroundStyle(.secondary)

            ForEach(confirmed) { w in
                HStack(spacing: 8) {
                    Circle().fill(semanticColor("green")).frame(width: 7, height: 7)
                    Text("\(conciseRowTitle(w)) 已重置恢复").font(.system(size: 12, weight: .medium))
                    Spacer()
                    if let d = w.last_quota_delta { Text(d).font(.system(size: 11)).foregroundStyle(semanticColor("green")) }
                }
                .padding(.horizontal, 10).padding(.vertical, 8)
                .background(semanticColor("green").opacity(0.1), in: RoundedRectangle(cornerRadius: 9, style: .continuous))
            }

            ForEach(highAnns) { ann in
                VStack(alignment: .leading, spacing: 5) {
                    HStack(spacing: 6) {
                        Circle().fill(semanticColor(ann.color)).frame(width: 7, height: 7)
                        Text("\(ann.agent) · \(ann.author)").font(.system(size: 12, weight: .semibold))
                        Spacer()
                        if let t = ann.announced_reset_at_shanghai {
                            Text(shortDateTime(t)).font(.system(size: 11, weight: .medium, design: .monospaced)).foregroundStyle(semanticColor(ann.color))
                        }
                    }
                    Text(ann.text).font(.system(size: 11.5)).foregroundStyle(.primary.opacity(0.9)).lineLimit(2)
                    if let u = ann.source_url, u.hasPrefix("http"), let url = URL(string: u) {
                        HStack {
                            Text(ann.time_kind_label).font(.system(size: 10)).foregroundStyle(.secondary)
                            Spacer()
                            Link("查看原帖 ↗", destination: url).font(.system(size: 10.5))
                        }
                    }
                }
                .padding(10)
                .background(Color.primary.opacity(0.045), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
            }

            ForEach(confs) { c in
                VStack(alignment: .leading, spacing: 4) {
                    HStack {
                        Circle().fill(semanticColor("purple")).frame(width: 7, height: 7)
                        Text("\(c.agent) 时间冲突 · 官方 \(shortDateTime(c.window_a_reset_shanghai)) vs 公告 \(shortDateTime(c.window_b_reset_shanghai))")
                            .font(.system(size: 11.5, weight: .medium)).lineLimit(2)
                    }
                    Text("可能属不同额度池，已分别保留").font(.system(size: 10.5)).foregroundStyle(semanticColor("purple"))
                }
                .padding(10)
                .background(semanticColor("purple").opacity(0.08), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
            }

            if confirmed.isEmpty && highAnns.isEmpty && confs.isEmpty {
                HStack(spacing: 7) {
                    Circle().fill(semanticColor("green")).frame(width: 6, height: 6)
                    Text("暂无新重置公告 · 实时监听社区追踪源与官方 RSS").font(.system(size: 11.5)).foregroundStyle(.secondary)
                    Spacer()
                }
                .padding(.horizontal, 10).padding(.vertical, 8)
                .background(Color.primary.opacity(0.03), in: RoundedRectangle(cornerRadius: 9, style: .continuous))
            }
        }
    }

    private func weeklyQuotaSection(_ data: DashboardPayload) -> some View {
        VStack(alignment: .leading, spacing: 7) {
            HStack {
                Text("周额度与周期").font(.system(size: 11, weight: .semibold)).foregroundStyle(.secondary)
                Spacer()
                Text("点击展开明细").font(.system(size: 10)).foregroundStyle(.tertiary)
            }
            if data.all_windows.isEmpty {
                Text("未检测到本地 CLI 额度源（如 agy / magpie），仅显示上方社区重置消息")
                    .font(.system(size: 11.5)).foregroundStyle(.secondary)
                    .padding(10).frame(maxWidth: .infinity, alignment: .leading)
                    .background(Color.primary.opacity(0.03), in: RoundedRectangle(cornerRadius: 9))
            } else {
                VStack(spacing: 4) {
                    ForEach(data.all_windows) { w in quotaRow(w) }
                }
            }
        }
    }

    private func quotaRow(_ w: QuotaWindowItem) -> some View {
        let isExpanded = store.expandedWindowId == w.window_id
        let pct = w.remaining_pct ?? 0

        return VStack(alignment: .leading, spacing: 7) {
            Button(action: {
                withAnimation(.easeInOut(duration: 0.14)) {
                    store.expandedWindowId = isExpanded ? nil : w.window_id
                }
            }) {
                HStack(spacing: 9) {
                    Circle().fill(semanticColor(w.color)).frame(width: 7, height: 7)
                    VStack(alignment: .leading, spacing: 1) {
                        Text(conciseRowTitle(w)).font(.system(size: 12.5, weight: .medium)).lineLimit(1)
                        if let sub = conciseSubLabel(w) {
                            Text(sub).font(.system(size: 10)).foregroundStyle(w.read_error != nil ? semanticColor("red") : .secondary).lineLimit(1)
                        }
                    }
                    Spacer(minLength: 6)
                    if w.read_status == "ok", w.remaining_pct != nil {
                        HStack(spacing: 5) {
                            GeometryReader { geo in
                                ZStack(alignment: .leading) {
                                    Capsule().fill(Color.primary.opacity(0.09))
                                    Capsule()
                                        .fill(pct < 20 ? semanticColor("red") : (w.color == "slate" ? Color.accentColor.opacity(0.8) : semanticColor(w.color)))
                                        .frame(width: max(2, geo.size.width * CGFloat(min(100, max(0, pct)) / 100.0)))
                                }
                            }
                            .frame(width: 34, height: 4)
                            Text("\(Int(pct.rounded()))%")
                                .font(.system(size: 11.5, design: .monospaced))
                                .foregroundStyle(pct < 20 ? semanticColor("red") : .secondary)
                                .frame(width: 34, alignment: .trailing)
                        }
                    }
                    VStack(alignment: .trailing, spacing: 1) {
                        Text(w.read_status != "ok" ? "失败" : shortCountdown(w.seconds_to_reset))
                            .font(.system(size: 12, weight: .semibold, design: .monospaced))
                            .foregroundStyle(w.color == "slate" ? .primary : semanticColor(w.color))
                        Text(shortDateTime(w.primary_reset_shanghai)).font(.system(size: 10, design: .monospaced)).foregroundStyle(.tertiary)
                    }
                    .frame(width: 72, alignment: .trailing)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            if isExpanded {
                Divider().opacity(0.3)
                VStack(alignment: .leading, spacing: 3.5) {
                    kv("账号", w.account_masked)
                    kv("重置时间", w.primary_reset_shanghai ?? "—")
                    if let x = w.x_announced_reset_at_shanghai { kv("公告时间", x) }
                    kv("原始时区", w.original_timezone ?? "UTC")
                    kv("上次读取", w.last_read_at_shanghai ?? "—")
                    if let d = w.last_quota_delta { kv("额度变化", d) }
                    kv("来源", "\(w.source_name) (\(w.credibility))")
                    HStack {
                        Spacer()
                        if let eid = w.evidence_id {
                            Button("原始证据") { store.loadEvidence(id: eid, title: conciseRowTitle(w)) }
                                .font(.system(size: 10.5)).buttonStyle(.bordered).controlSize(.mini)
                        }
                    }
                }
                .padding(.top, 2)
            }
        }
        .padding(.horizontal, 10).padding(.vertical, 7.5)
        .background(Color.primary.opacity(isExpanded ? 0.065 : 0.032), in: RoundedRectangle(cornerRadius: 9, style: .continuous))
    }

    private func kv(_ k: String, _ v: String) -> some View {
        HStack(alignment: .top, spacing: 6) {
            Text(k).font(.system(size: 10.5)).foregroundStyle(.secondary).frame(width: 56, alignment: .leading)
            Text(v).font(.system(size: 10.5)).textSelection(.enabled)
            Spacer(minLength: 0)
        }
    }

    private func bottomBar(_ data: DashboardPayload) -> some View {
        let failCount = data.sections.conflicts_and_failures.failed_sources.count + data.sections.conflicts_and_failures.failed_windows.count
        return HStack {
            if failCount > 0 {
                Button(action: { store.showSourceDrawer = true }) {
                    HStack(spacing: 4) {
                        Circle().fill(semanticColor("gray")).frame(width: 6, height: 6)
                        Text("\(failCount) 个来源受限").font(.system(size: 10.5)).foregroundStyle(.secondary)
                    }
                }.buttonStyle(.plain)
            } else {
                Text("全部来源正常").font(.system(size: 10.5)).foregroundStyle(.tertiary)
            }
            Spacer()
            if isPopover {
                Button("退出", action: onQuit).font(.system(size: 10.5)).buttonStyle(.plain).foregroundStyle(.secondary)
            }
        }
        .padding(.horizontal, 14).padding(.vertical, 7)
    }

    private var offlineView: some View {
        VStack(spacing: 8) {
            Spacer()
            Image(systemName: "wifi.slash").font(.system(size: 22)).foregroundStyle(.secondary)
            Text("本地监控服务未连接").font(.system(size: 13, weight: .medium))
            Button("重试") { store.fetchDashboard() }.buttonStyle(.borderedProminent).controlSize(.small)
            Spacer()
        }
    }

    private var evidenceSheet: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text("原始证据 · \(store.evidenceTitle)").font(.system(size: 13, weight: .semibold))
                Spacer()
                Button("关闭") { store.evidenceText = nil }.keyboardShortcut(.cancelAction)
            }
            Divider()
            ScrollView {
                Text(store.evidenceText ?? "").font(.system(size: 11, design: .monospaced)).textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        .padding(14).frame(width: 480, height: 380)
    }

    private var sourceStatusSheet: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text("受限来源详情").font(.system(size: 13, weight: .semibold))
                Spacer()
                Button("关闭") { store.showSourceDrawer = false }.keyboardShortcut(.cancelAction)
            }
            Divider()
            ScrollView {
                VStack(alignment: .leading, spacing: 8) {
                    ForEach(store.data?.sections.conflicts_and_failures.failed_sources ?? []) { s in
                        VStack(alignment: .leading, spacing: 2) {
                            Text("P\(s.priority) · \(s.source_name)").font(.system(size: 12, weight: .medium))
                            Text(s.last_error ?? "读取失败").font(.system(size: 11)).foregroundStyle(.secondary)
                        }
                        .padding(8).frame(maxWidth: .infinity, alignment: .leading)
                        .background(Color.primary.opacity(0.04), in: RoundedRectangle(cornerRadius: 8))
                    }
                }
            }
        }
        .padding(14).frame(width: 440, height: 320)
    }
}

// MARK: - AppDelegate

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate {
    private var statusItem: NSStatusItem!
    private var popover: NSPopover!
    private var mainWindow: NSWindow?
    private let store = RadarStore()
    private let toastController = ToastWindowController()

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory)
        setupStatusItem()
        setupPopover()
        store.onStatusChange = { [weak self] payload in self?.updateStatusBarTitle(payload) }
        store.onAlertToast = { [weak self] alert in self?.toastController.show(alert) { self?.openStandaloneWindow() } }
        store.startPolling()
        if CommandLine.arguments.contains("--show-window") {
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) { self.openStandaloneWindow() }
        }
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        openStandaloneWindow()
        return true
    }

    private func setupStatusItem() {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        if let button = statusItem.button {
            button.imagePosition = .imageLeading
            button.action = #selector(togglePopover(_:))
            button.sendAction(on: [.leftMouseUp, .rightMouseUp])
            button.target = self
            updateStatusBarTitle(nil)
        }
    }

    private func setupPopover() {
        popover = NSPopover()
        popover.behavior = .transient
        popover.animates = true
        popover.contentSize = NSSize(width: 372, height: 510)
        popover.contentViewController = NSHostingController(
            rootView: RadarRootView(
                store: store, isPopover: true,
                onOpenWindow: { [weak self] in self?.popover.performClose(nil); self?.openStandaloneWindow() },
                onQuit: { NSApp.terminate(nil) }
            )
        )
    }

    private func makeDot(color: NSColor) -> NSImage {
        let img = NSImage(size: NSSize(width: 12, height: 12))
        img.lockFocus()
        color.withAlphaComponent(0.25).setFill()
        NSBezierPath(ovalIn: NSRect(x: 1, y: 1, width: 10, height: 10)).fill()
        color.setFill()
        NSBezierPath(ovalIn: NSRect(x: 3, y: 3, width: 6, height: 6)).fill()
        img.unlockFocus()
        img.isTemplate = false
        return img
    }

    private func updateStatusBarTitle(_ payload: DashboardPayload?) {
        guard let button = statusItem.button else { return }
        guard let data = payload else {
            button.image = makeDot(color: .systemGray)
            button.title = " Radar"
            return
        }
        let hasNews = data.sections.announced_unconfirmed.announcements.contains {
            ($0.credibility == "official" || $0.credibility == "high") && $0.time_kind_label != "预测预警"
        }
        if data.summary.conflict_count > 0 || hasNews {
            button.image = makeDot(color: .systemPurple)
            button.title = data.summary.conflict_count > 0 ? " 重置冲突" : " 新重置消息"
            return
        }
        if let redWin = data.sections.upcoming.first(where: { $0.color == "red" }) {
            button.image = makeDot(color: .systemRed)
            button.title = " \(shortAgent(redWin.agent)) \(shortCountdown(redWin.seconds_to_reset))"
            return
        }
        if let confWin = data.sections.confirmed_reset.windows.first {
            button.image = makeDot(color: .systemGreen)
            button.title = " \(shortAgent(confWin.agent)) 已重置"
            return
        }
        if let soon = data.sections.upcoming.first {
            button.image = makeDot(color: nsSemanticColor(soon.color == "slate" ? "green" : soon.color))
            button.title = " \(shortAgent(soon.agent)) \(shortCountdown(soon.seconds_to_reset))"
            return
        }
        button.image = makeDot(color: .systemGreen)
        button.title = " Radar"
    }

    @objc private func togglePopover(_ sender: Any?) {
        guard let button = statusItem.button else { return }
        if let event = NSApp.currentEvent, event.type == .rightMouseUp {
            let menu = NSMenu()
            menu.addItem(NSMenuItem(title: "打开独立窗口", action: #selector(menuOpenWindow), keyEquivalent: "o"))
            menu.addItem(NSMenuItem(title: "刷新全部来源", action: #selector(menuRefresh), keyEquivalent: "r"))
            menu.addItem(NSMenuItem(title: "清理已重置记录", action: #selector(menuCleanup), keyEquivalent: "k"))
            menu.addItem(NSMenuItem(title: "测试提醒弹窗", action: #selector(menuTestNotif), keyEquivalent: "t"))
            menu.addItem(.separator())
            menu.addItem(NSMenuItem(title: "退出 ResetRadar", action: #selector(menuQuit), keyEquivalent: "q"))
            statusItem.menu = menu
            button.performClick(nil)
            statusItem.menu = nil
            return
        }
        if popover.isShown {
            popover.performClose(sender)
        } else {
            store.fetchDashboard()
            popover.show(relativeTo: button.bounds, of: button, preferredEdge: .minY)
            popover.contentViewController?.view.window?.makeKey()
        }
    }

    @objc private func menuOpenWindow() { openStandaloneWindow() }
    @objc private func menuRefresh() { store.refreshAllNow() }
    @objc private func menuCleanup() { store.cleanupCompleted() }
    @objc private func menuTestNotif() { store.sendTestNotification() }
    @objc private func menuQuit() { NSApp.terminate(nil) }

    func openStandaloneWindow() {
        if let win = mainWindow {
            positionOnPrimaryDisplay(win)
            win.makeKeyAndOrderFront(nil)
            NSApp.activate(ignoringOtherApps: true)
            return
        }
        let win = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 460, height: 580),
            styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
            backing: .buffered, defer: false
        )
        win.title = "ResetRadar"
        win.titleVisibility = .hidden
        win.titlebarAppearsTransparent = true
        win.isMovableByWindowBackground = true
        win.isReleasedWhenClosed = false
        win.contentViewController = NSHostingController(
            rootView: RadarRootView(store: store, isPopover: false, onOpenWindow: {}, onQuit: { NSApp.terminate(nil) })
                .background(.ultraThinMaterial)
        )
        positionOnPrimaryDisplay(win)
        win.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        self.mainWindow = win
    }

    private func positionOnPrimaryDisplay(_ win: NSWindow) {
        let vf = primaryDisplayScreen().visibleFrame
        let size = win.frame.size
        win.setFrameOrigin(NSPoint(x: vf.midX - size.width / 2, y: vf.midY - size.height / 2))
    }
}

@main
struct ResetRadarAppMain {
    static func main() {
        let app = NSApplication.shared
        let delegate = AppDelegate()
        app.delegate = delegate
        app.run()
    }
}
