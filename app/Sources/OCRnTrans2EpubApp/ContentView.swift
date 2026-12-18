import SwiftUI
import AppKit
import UniformTypeIdentifiers

struct ContentView: View {
    @StateObject private var engine = Engine()

    @AppStorage("lastPdfPath") private var pdfPath: String = ""
    @AppStorage("lastPages") private var pages: String = ""
    @AppStorage("lastTitle") private var title: String = ""
    @AppStorage("lastOutPath") private var outPath: String = ""
    @AppStorage("lastUseOut") private var useOut: Bool = false
    @AppStorage("lastTranslate") private var translate: Bool = true
    @AppStorage("lastForce") private var force: Bool = false
    @AppStorage("lastWorkers") private var workers: Int = 4
    @AppStorage("lastConcurrency") private var concurrency: Int = 4
    @AppStorage("lastLangs") private var langs: String = "en-US,zh-Hans"

    @State private var showImporter = false
    @State private var showSettings = false
    @State private var dragOver = false

    private var pdfURL: URL? {
        pdfPath.isEmpty ? nil : URL(fileURLWithPath: pdfPath)
    }

    private var engineRoot: URL {
        if let env = ProcessInfo.processInfo.environment["OCRNTRANS2EPUB_ROOT"], !env.isEmpty {
            let u = URL(fileURLWithPath: env)
            if isEngineRoot(u) { return u }
        }
        let fm = FileManager.default
        var candidates: [URL] = []
        // Self-contained release app: Contents/Resources/engine
        if let res = Bundle.main.resourceURL {
            candidates.append(res.appendingPathComponent("engine"))
        }
        // Bundled layout: <project>/app/dist/OCRnTrans2Epub.app -> project root
        let bundle = Bundle.main.bundleURL
        if bundle.pathExtension == "app" {
            candidates.append(bundle.deletingLastPathComponent()
                .deletingLastPathComponent()
                .deletingLastPathComponent())
        }
        // Walk up from the executable (e.g. app/.build/release/OCRnTrans2EpubApp)
        let exe = URL(fileURLWithPath: CommandLine.arguments[0]).resolvingSymlinksInPath()
        var dir = exe.deletingLastPathComponent()
        for _ in 0..<5 {
            candidates.append(dir)
            dir = dir.deletingLastPathComponent()
        }
        // Fall back to the current working directory
        candidates.append(URL(fileURLWithPath: fm.currentDirectoryPath))
        for c in candidates where isEngineRoot(c) { return c }
        return URL(fileURLWithPath: fm.currentDirectoryPath)
    }

    private func isEngineRoot(_ u: URL) -> Bool {
        EngineLayout.isEngineRoot(u)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            header
            fileSection
            optionsSection
            runBar
            costSection
            logSection
        }
        .padding(16)
        .frame(minWidth: 760, minHeight: 640)
        .sheet(isPresented: $showSettings) { SettingsView() }
        .fileImporter(isPresented: $showImporter,
                      allowedContentTypes: [UTType.pdf],
                      allowsMultipleSelection: false) { result in
            switch result {
            case .success(let urls):
                if let u = urls.first {
                    pdfPath = u.path
                    title = u.deletingPathExtension().lastPathComponent
                }
            case .failure(let err):
                engine.status = "选择文件失败: \(err.localizedDescription)"
            }
        }
    }

    // MARK: header

    private var header: some View {
        HStack(alignment: .firstTextBaseline) {
            VStack(alignment: .leading, spacing: 2) {
                Text("PDF → 双语 EPUB")
                    .font(.title2.weight(.semibold))
                Text("PDF 解析 · Apple Vision OCR · DeepSeek 翻译 · EPUB3")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            Spacer()
            if engine.isRunning {
                ProgressView().scaleEffect(0.75)
            }
            Text(engine.status)
                .font(.callout)
                .foregroundStyle(engine.isRunning ? .primary : .secondary)
                .lineLimit(1)
                .truncationMode(.middle)
            Button {
                showSettings = true
            } label: {
                Label("API 设置", systemImage: "key")
            }
            .disabled(engine.isRunning)
        }
    }

    // MARK: file

    private var fileSection: some View {
        GroupBox("输入") {
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 8) {
                    Image(systemName: "doc.richtext")
                    TextField("PDF 路径（或拖入 PDF）", text: $pdfPath)
                        .textFieldStyle(.roundedBorder)
                        .disabled(engine.isRunning)
                    Button("选择…") { showImporter = true }
                        .disabled(engine.isRunning)
                }
                if let u = pdfURL, FileManager.default.fileExists(atPath: u.path) {
                    Text("已选择: \(u.lastPathComponent)")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .onAppear {
                            if title.isEmpty { title = u.deletingPathExtension().lastPathComponent }
                        }
                } else if !pdfPath.isEmpty {
                    Text("文件不存在: \(pdfPath)")
                        .font(.caption)
                        .foregroundStyle(.red)
                }
                HStack(spacing: 8) {
                    Text("标题")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    TextField("默认使用文件名", text: $title)
                        .textFieldStyle(.roundedBorder)
                        .disabled(engine.isRunning)
                }
            }
            .padding(.vertical, 2)
        }
        .overlay(alignment: .center) {
            if dragOver {
                RoundedRectangle(cornerRadius: 8)
                    .strokeBorder(Color.accentColor, style: StrokeStyle(lineWidth: 2, dash: [6, 4]))
                    .background(Color.accentColor.opacity(0.08))
                    .allowsHitTesting(false)
            }
        }
        .onDrop(of: [UTType.fileURL.identifier], isTargeted: $dragOver) { providers in
            guard let provider = providers.first else { return false }
            provider.loadItem(forTypeIdentifier: UTType.fileURL.identifier, options: nil) { item, _ in
                var url: URL?
                if let data = item as? Data {
                    url = URL(dataRepresentation: data, relativeTo: nil)
                } else if let u = item as? URL {
                    url = u
                }
                if let u = url, u.pathExtension.lowercased() == "pdf" {
                    DispatchQueue.main.async {
                        pdfPath = u.path
                        title = u.deletingPathExtension().lastPathComponent
                    }
                }
            }
            return true
        }
    }

    // MARK: options

    private var optionsSection: some View {
        GroupBox("参数") {
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 12) {
                    LabeledField(label: "页码", placeholder: "如 0-2,10（留空为全部）", text: $pages, width: 160)
                    LabeledField(label: "OCR 语言", placeholder: "en-US,zh-Hans", text: $langs, width: 150)
                }
                HStack(spacing: 16) {
                    Toggle("翻译", isOn: $translate)
                    Toggle("忽略缓存重跑", isOn: $force)
                    Spacer()
                    HStack(spacing: 6) {
                        Text("OCR 线程").font(.caption).foregroundStyle(.secondary)
                        Stepper(value: $workers, in: 1...8) { Text("\(workers)") }
                    }
                    HStack(spacing: 6) {
                        Text("翻译并发").font(.caption).foregroundStyle(.secondary)
                        Stepper(value: $concurrency, in: 1...8) { Text("\(concurrency)") }
                    }
                }
                .disabled(engine.isRunning)
                HStack(spacing: 8) {
                    Toggle("自定义输出路径", isOn: $useOut)
                        .disabled(engine.isRunning)
                    TextField("默认: output/<文件名>.bilingual.epub", text: $outPath)
                        .textFieldStyle(.roundedBorder)
                        .disabled(engine.isRunning || !useOut)
                    Button("…") { chooseOutput() }
                        .disabled(engine.isRunning || !useOut)
                }
            }
            .padding(.vertical, 2)
        }
    }

    private func chooseOutput() {
        let panel = NSSavePanel()
        panel.allowedContentTypes = [UTType(filenameExtension: "epub") ?? .data]
        panel.nameFieldStringValue = (title.isEmpty ? "output" : title) + ".bilingual.epub"
        panel.canCreateDirectories = true
        if panel.runModal() == .OK, let u = panel.url {
            outPath = u.path
        }
    }

    // MARK: run

    private var runBar: some View {
        HStack(spacing: 10) {
            Button {
                start()
            } label: {
                Label("开始转换", systemImage: "play.fill")
            }
            .keyboardShortcut(.return, modifiers: .command)
            .disabled(engine.isRunning || pdfURL == nil)

            Button(role: .destructive) {
                engine.stop()
            } label: {
                Label("停止", systemImage: "stop.fill")
            }
            .disabled(!engine.isRunning)

            Button {
                start(estimate: true)
            } label: {
                Label("预估费用", systemImage: "dollarsign.circle")
            }
            .disabled(engine.isRunning || pdfURL == nil || !translate)

            Spacer()

            if let out = engine.outputURL {
                Button {
                    NSWorkspace.shared.activateFileViewerSelecting([out])
                } label: {
                    Label("在 Finder 中显示", systemImage: "folder")
                }
                Button {
                    NSWorkspace.shared.open(out)
                } label: {
                    Label("打开 EPUB", systemImage: "book")
                }
            }
        }
    }

    private func start(estimate: Bool = false) {
        guard let u = pdfURL, FileManager.default.fileExists(atPath: u.path) else {
            engine.status = "请先选择有效的 PDF"
            return
        }
        var outURL: URL? = nil
        if useOut {
            let p = outPath.trimmingCharacters(in: .whitespacesAndNewlines)
            if !p.isEmpty { outURL = URL(fileURLWithPath: p) }
        }
        let cfg = RunConfig(
            pdfURL: u,
            pages: pages,
            title: title,
            outURL: outURL,
            translate: translate,
            force: force,
            workers: workers,
            concurrency: concurrency,
            langs: langs,
            engineRoot: engineRoot,
            estimate: estimate
        )
        engine.run(cfg)
    }

    // MARK: cost

    @ViewBuilder
    private var costSection: some View {
        if engine.estimateSummary != nil || engine.usageSummary != nil {
            GroupBox("费用") {
                VStack(alignment: .leading, spacing: 4) {
                    if let est = engine.estimateSummary {
                        Text(est)
                            .font(.callout)
                            .textSelection(.enabled)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    if let use = engine.usageSummary {
                        Text(use)
                            .font(.callout)
                            .textSelection(.enabled)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.vertical, 2)
            }
        }
    }

    // MARK: log

    private var logSection: some View {
        GroupBox {
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 1) {
                        ForEach(Array(engine.logLines.enumerated()), id: \.offset) { idx, line in
                            Text(line)
                                .font(.system(.caption, design: .monospaced))
                                .foregroundStyle(line.contains("错误") || line.contains("失败") ? Color.red : Color.primary)
                                .textSelection(.enabled)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .id(idx)
                        }
                    }
                    .padding(6)
                }
                .frame(minHeight: 220)
                .background(Color(nsColor: .textBackgroundColor))
                .clipShape(RoundedRectangle(cornerRadius: 6))
                .onChange(of: engine.logLines.count) { _, newCount in
                    if newCount > 0 {
                        withAnimation(.linear(duration: 0.1)) {
                            proxy.scrollTo(newCount - 1, anchor: .bottom)
                        }
                    }
                }
            }
        } label: {
            HStack {
                Text("日志")
                Spacer()
                if let code = engine.exitCode {
                    Text("退出码 \(code)")
                        .font(.caption)
                        .foregroundStyle(code == 0 ? Color.secondary : Color.red)
                }
            }
        }
    }
}

private struct LabeledField: View {
    let label: String
    let placeholder: String
    @Binding var text: String
    var width: CGFloat = 150

    var body: some View {
        HStack(spacing: 6) {
            Text(label)
                .font(.caption)
                .foregroundStyle(.secondary)
            TextField(placeholder, text: $text)
                .textFieldStyle(.roundedBorder)
                .frame(width: width)
        }
    }
}
