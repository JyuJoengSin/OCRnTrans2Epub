import SwiftUI
import Foundation

enum AppConfig {
    static var configURL: URL {
        if let env = ProcessInfo.processInfo.environment["OCRNTRANS2EPUB_CONFIG"], !env.isEmpty {
            return URL(fileURLWithPath: env)
        }
        return FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Application Support/OCRnTrans2Epub/config.json")
    }

    static func load() -> [String: String] {
        guard let data = try? Data(contentsOf: configURL),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            return [:]
        }
        var out: [String: String] = [:]
        for (k, v) in obj {
            if let s = v as? String { out[k] = s }
        }
        return out
    }

    static func save(_ dict: [String: String]) throws {
        let url = configURL
        try FileManager.default.createDirectory(at: url.deletingLastPathComponent(),
                                                withIntermediateDirectories: true)
        var clean: [String: String] = [:]
        for (k, v) in dict where !v.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            clean[k] = v.trimmingCharacters(in: .whitespacesAndNewlines)
        }
        let data = try JSONSerialization.data(withJSONObject: clean,
                                              options: [.prettyPrinted, .sortedKeys])
        try data.write(to: url, options: .atomic)
        try? FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: url.path)
    }
}

struct SettingsView: View {
    @Environment(\.dismiss) private var dismiss

    @State private var apiKey: String = ""
    @State private var baseURL: String = "https://api.deepseek.com"
    @State private var model: String = "deepseek-chat"
    @State private var status: String = ""
    @State private var statusIsError = false
    @State private var testing = false
    @State private var saved = false

    private let defaultBaseURL = "https://api.deepseek.com"
    private let defaultModel = "deepseek-chat"

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                Text("DeepSeek API 设置")
                    .font(.title3.weight(.semibold))
                Spacer()
                Button("关闭") { dismiss() }
            }

            Text("密钥保存在本机 ~/Library/Application Support/OCRnTrans2Epub/config.json（权限 0600）。留空时如果本机已配置 codewhale 的 deepseek 凭据会自动回退使用。")
                .font(.caption)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)

            Grid(alignment: .leading, horizontalSpacing: 10, verticalSpacing: 10) {
                GridRow {
                    Text("API Key").gridColumnAlignment(.trailing)
                    SecureField("sk-…", text: $apiKey)
                        .textFieldStyle(.roundedBorder)
                }
                GridRow {
                    Text("Base URL")
                    TextField(defaultBaseURL, text: $baseURL)
                        .textFieldStyle(.roundedBorder)
                }
                GridRow {
                    Text("模型")
                    TextField("默认 deepseek-chat（服务端为 deepseek-flash）", text: $model)
                        .textFieldStyle(.roundedBorder)
                }
            }

            HStack(spacing: 10) {
                Button {
                    testConnection()
                } label: {
                    if testing {
                        ProgressView().scaleEffect(0.6).frame(width: 14, height: 14)
                    } else {
                        Text("测试连接")
                    }
                }
                .disabled(testing || apiKey.trimmingCharacters(in: .whitespaces).isEmpty)

                Button("回复默认地址") {
                    baseURL = defaultBaseURL
                    model = defaultModel
                }
                Spacer()
                Button("保存") { save() }
                    .keyboardShortcut(.defaultAction)
            }

            if !status.isEmpty {
                Text(status)
                    .font(.callout)
                    .foregroundStyle(statusIsError ? Color.red : Color.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if saved {
                Text("已保存").font(.callout).foregroundStyle(.green)
            }
        }
        .padding(20)
        .frame(width: 520)
        .onAppear { load() }
    }

    private func load() {
        let cfg = AppConfig.load()
        apiKey = cfg["api_key"] ?? ""
        baseURL = cfg["base_url"] ?? defaultBaseURL
        model = cfg["model"] ?? defaultModel
    }

    private func save() {
        do {
            var cfg = AppConfig.load()
            let key = apiKey.trimmingCharacters(in: .whitespacesAndNewlines)
            let url = baseURL.trimmingCharacters(in: .whitespacesAndNewlines)
            let mdl = model.trimmingCharacters(in: .whitespacesAndNewlines)
            // Preserve any other keys the app doesn't expose
            if key.isEmpty { cfg.removeValue(forKey: "api_key") } else { cfg["api_key"] = key }
            if url.isEmpty || url == defaultBaseURL { cfg.removeValue(forKey: "base_url") } else { cfg["base_url"] = url }
            if mdl.isEmpty || mdl == defaultModel { cfg.removeValue(forKey: "model") } else { cfg["model"] = mdl }
            try AppConfig.save(cfg)
            saved = true
            status = ""
            statusIsError = false
        } catch {
            status = "保存失败: \(error.localizedDescription)"
            statusIsError = true
            saved = false
        }
    }

    private func testConnection() {
        let key = apiKey.trimmingCharacters(in: .whitespacesAndNewlines)
        var urlStr = baseURL.trimmingCharacters(in: .whitespacesAndNewlines)
        if urlStr.isEmpty { urlStr = defaultBaseURL }
        if urlStr.hasSuffix("/chat/completions") {
            urlStr = String(urlStr.dropLast("/chat/completions".count))
        }
        urlStr = urlStr.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: urlStr + "/models") else {
            status = "Base URL 格式无效"
            statusIsError = true
            return
        }
        var req = URLRequest(url: url, timeoutInterval: 20)
        req.setValue("Bearer \(key)", forHTTPHeaderField: "Authorization")
        testing = true
        status = "正在连接…"
        statusIsError = false
        Task {
            do {
                let (data, resp) = try await URLSession.shared.data(for: req)
                let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
                await MainActor.run {
                    testing = false
                    if code == 200 {
                        var names: [String] = []
                        if let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                           let list = obj["data"] as? [[String: Any]] {
                            names = list.compactMap { $0["id"] as? String }
                        }
                        status = "连接成功" + (names.isEmpty ? "" : "（可用模型: \(names.prefix(4).joined(separator: ", ")))")
                        statusIsError = false
                    } else if code == 401 || code == 403 {
                        status = "认证失败（HTTP \(code)）：API Key 无效"
                        statusIsError = true
                    } else {
                        status = "服务器返回 HTTP \(code)"
                        statusIsError = true
                    }
                }
            } catch {
                await MainActor.run {
                    testing = false
                    status = "连接失败: \(error.localizedDescription)"
                    statusIsError = true
                }
            }
        }
    }
}
