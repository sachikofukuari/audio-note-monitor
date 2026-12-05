import Foundation

public final class PythonBridge: @unchecked Sendable {
    public typealias EventHandler = @MainActor @Sendable ([String: Any]) -> Void

    private let ioQueue = DispatchQueue(label: "com.audionotemonitor.bridge.io", qos: .userInitiated)
    private var process: Process?
    private var stdinPipe: Pipe?
    private var stdoutPipe: Pipe?
    private var stderrPipe: Pipe?
    private var lineBuffer = Data()
    private static let maxLineBufferBytes = 16 * 1024 * 1024
    private var onEvent: EventHandler?
    private var isShuttingDown = false

    public init() {}

    deinit {
        shutdown()
    }

    public func start(onEvent: @escaping EventHandler) throws {
        self.onEvent = onEvent
        self.isShuttingDown = false

        let (appRoot, nativeDir, resourceRoot) = Self.resolvePaths()
        let runtimeSelection = Self.resolvePythonRuntime(appRoot: appRoot, resourceRoot: resourceRoot)

        let proc = Process()
        if runtimeSelection.bundledRuntimeRoot != nil {
            proc.executableURL = URL(fileURLWithPath: runtimeSelection.pythonPath)
            proc.arguments = ["-u", "-m", "anm2.bridge.server"]
        } else {
            proc.executableURL = URL(fileURLWithPath: "/usr/bin/arch")
            proc.arguments = ["-arm64", runtimeSelection.pythonPath, "-u", "-m", "anm2.bridge.server"]
        }
        proc.currentDirectoryURL = appRoot

        var env = ProcessInfo.processInfo.environment
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTORCH_ENABLE_MPS_FALLBACK"] = "1"
        let existingPyPath = env["PYTHONPATH"] ?? ""
        env["PYTHONPATH"] = existingPyPath.isEmpty ? appRoot.path : "\(appRoot.path):\(existingPyPath)"

        if let bundledRoot = runtimeSelection.bundledRuntimeRoot {
            env["PYTHONHOME"] = bundledRoot.path
            env["PYTHONNOUSERSITE"] = "1"
            env["ANM2_BUNDLED_RUNTIME"] = "1"
            let runtimeBin = bundledRoot.appendingPathComponent("bin").path
            let cliBin = runtimeSelection.cliBinDir?.path
            var pathPrefixes: [String] = []
            if let cliBin, !cliBin.isEmpty {
                pathPrefixes.append(cliBin)
            }
            pathPrefixes.append(runtimeBin)
            let existingPath = env["PATH"] ?? "/usr/bin:/bin:/usr/sbin:/sbin"
            env["PATH"] = (pathPrefixes + [existingPath]).filter { !$0.isEmpty }.joined(separator: ":")
        } else if let cliBin = runtimeSelection.cliBinDir?.path,
                  FileManager.default.fileExists(atPath: cliBin) {
            let existingPath = env["PATH"] ?? "/usr/bin:/bin:/usr/sbin:/sbin"
            env["PATH"] = existingPath.isEmpty ? cliBin : "\(cliBin):\(existingPath)"
        }

        if let helper = nativeDir?.appendingPathComponent("system-audio-capture"),
           FileManager.default.isExecutableFile(atPath: helper.path) {
            env["AUDIO_NOTE_MONITOR_HELPER"] = helper.path
        }
        env["ANM2_APP_BUNDLE_PATH"] = Bundle.main.bundlePath
        env["ANM2_HOST_PID"] = "\(ProcessInfo.processInfo.processIdentifier)"
        proc.environment = env

        let inPipe = Pipe()
        let outPipe = Pipe()
        let errPipe = Pipe()
        proc.standardInput = inPipe
        proc.standardOutput = outPipe
        proc.standardError = errPipe

        outPipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let chunk = handle.availableData
            guard let self else { return }
            if chunk.isEmpty {
                handle.readabilityHandler = nil
                return
            }
            self.consumeStdoutData(chunk)
        }

        errPipe.fileHandleForReading.readabilityHandler = { handle in
            let chunk = handle.availableData
            if chunk.isEmpty {
                handle.readabilityHandler = nil
                return
            }
            if let text = String(data: chunk, encoding: .utf8), !text.isEmpty {
                fputs("[anm2.bridge] \(text)", stderr)
            }
        }

        proc.terminationHandler = { [weak self] finished in
            guard let self else { return }
            let code = finished.terminationStatus
            let shutting = self.isShuttingDown
            if !shutting {
                let handler = self.onEvent
                Task { @MainActor in
                    handler?([
                        "event": "bridge_exited",
                        "code": Int(code)
                    ])
                }
            }
        }

        try proc.run()
        self.process = proc
        self.stdinPipe = inPipe
        self.stdoutPipe = outPipe
        self.stderrPipe = errPipe
    }

    public func send(_ command: [String: Any]) {
        guard let data = try? JSONSerialization.data(withJSONObject: command, options: []) else {
            return
        }
        var framed = data
        framed.append(0x0A)
        let bytes = framed
        ioQueue.async { [weak self] in
            guard let self, let pipe = self.stdinPipe else { return }
            do {
                try pipe.fileHandleForWriting.write(contentsOf: bytes)
            } catch {
                fputs("[anm2.bridge] write failed: \(error)\n", stderr)
            }
        }
    }

    public func shutdown() {
        isShuttingDown = true
        if let pipe = stdinPipe,
           let data = try? JSONSerialization.data(withJSONObject: ["cmd": "shutdown"], options: []) {
            var framed = data
            framed.append(0x0A)
            try? pipe.fileHandleForWriting.write(contentsOf: framed)
            try? pipe.fileHandleForWriting.close()
        }
        stdoutPipe?.fileHandleForReading.readabilityHandler = nil
        stderrPipe?.fileHandleForReading.readabilityHandler = nil
        try? stdoutPipe?.fileHandleForReading.close()
        try? stderrPipe?.fileHandleForReading.close()
        if let proc = process, proc.isRunning {
            usleep(120_000)
            if proc.isRunning {
                proc.terminate()
            }
        }
        process = nil
        stdinPipe = nil
        stdoutPipe = nil
        stderrPipe = nil
        onEvent = nil
        ioQueue.async { [weak self] in
            self?.lineBuffer.removeAll(keepingCapacity: false)
        }
    }

    private func consumeStdoutData(_ data: Data) {
        ioQueue.async { [weak self] in
            guard let self else { return }
            if self.lineBuffer.count + data.count > Self.maxLineBufferBytes {
                fputs("[anm2.bridge] warning: lineBuffer exceeded 16 MB; resetting\n", stderr)
                self.lineBuffer.removeAll(keepingCapacity: false)
            }
            self.lineBuffer.append(data)
            while let nl = self.lineBuffer.firstIndex(of: 0x0A) {
                let lineData = self.lineBuffer.subdata(in: self.lineBuffer.startIndex..<nl)
                self.lineBuffer.removeSubrange(self.lineBuffer.startIndex...nl)
                guard !lineData.isEmpty else { continue }
                if let handler = self.onEvent {
                    let frame = lineData
                    Task { @MainActor in
                        guard let obj = try? JSONSerialization.jsonObject(with: frame, options: []),
                              let dict = obj as? [String: Any] else {
                            return
                        }
                        handler(dict)
                    }
                }
            }
            if self.lineBuffer.isEmpty {
                self.lineBuffer = Data()
            }
        }
    }

    private struct RuntimeSelection {
        let pythonPath: String
        let bundledRuntimeRoot: URL?
        let cliBinDir: URL?
    }

    private static func resolvePaths() -> (appRoot: URL, nativeDir: URL?, resourceRoot: URL?) {
        let fm = FileManager.default
        if let resURL = Bundle.main.resourceURL {
            let bundledApp = resURL.appendingPathComponent("app", isDirectory: true)
            if fm.fileExists(atPath: bundledApp.appendingPathComponent("anm2/bridge/server.py").path) {
                return (bundledApp, resURL.appendingPathComponent("native", isDirectory: true), resURL)
            }
        }

        // Dev fallback: walk upward from current working directory and executable URL
        var probeDirs: [URL] = [URL(fileURLWithPath: fm.currentDirectoryPath)]
        if let exeURL = Bundle.main.executableURL {
            var cur = exeURL.deletingLastPathComponent()
            for _ in 0..<6 {
                probeDirs.append(cur)
                cur = cur.deletingLastPathComponent()
            }
        }
        for dir in probeDirs {
            if fm.fileExists(atPath: dir.appendingPathComponent("anm2/bridge/server.py").path) {
                return (dir, dir.appendingPathComponent("native", isDirectory: true), nil)
            }
        }
        return (URL(fileURLWithPath: fm.currentDirectoryPath), nil, nil)
    }

    private static func resolvePythonRuntime(appRoot: URL, resourceRoot: URL?) -> RuntimeSelection {
        let fm = FileManager.default
        let resBase = resourceRoot ?? appRoot.deletingLastPathComponent()
        let cliBinURL = resBase.appendingPathComponent("bin", isDirectory: true)
        let cliBinDir: URL? = fm.fileExists(atPath: cliBinURL.path) ? cliBinURL : nil

        if let envPy = ProcessInfo.processInfo.environment["ANM2_PYTHON"],
           !envPy.isEmpty,
           fm.isExecutableFile(atPath: envPy),
           probePython(envPy, appRoot: appRoot) {
            return RuntimeSelection(pythonPath: envPy, bundledRuntimeRoot: nil, cliBinDir: cliBinDir)
        }

        let bundledRoot = resBase.appendingPathComponent("runtime", isDirectory: true)
        let bundledPython = bundledRoot.appendingPathComponent("bin/python3")
        if fm.isExecutableFile(atPath: bundledPython.path) {
            return RuntimeSelection(
                pythonPath: bundledPython.path,
                bundledRuntimeRoot: bundledRoot,
                cliBinDir: cliBinDir
            )
        }

        return RuntimeSelection(
            pythonPath: findArm64Python(appRoot: appRoot),
            bundledRuntimeRoot: nil,
            cliBinDir: cliBinDir
        )
    }

    private static func findArm64Python(appRoot: URL) -> String {
        let fm = FileManager.default
        var candidates: [String] = []

        if let envPy = ProcessInfo.processInfo.environment["ANM2_PYTHON"], !envPy.isEmpty {
            candidates.append(envPy)
        }

        let cacheFile = fm.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Application Support/AudioNoteMonitor/python_path.txt")
        if let cached = try? String(contentsOf: cacheFile, encoding: .utf8)
            .trimmingCharacters(in: .whitespacesAndNewlines),
           !cached.isEmpty {
            candidates.append(cached)
        }

        candidates.append(contentsOf: [
            "/Library/Frameworks/Python.framework/Versions/3.14/bin/python3",
            "/Library/Frameworks/Python.framework/Versions/3.13/bin/python3",
            "/Library/Frameworks/Python.framework/Versions/3.12/bin/python3",
            "/opt/homebrew/bin/python3",
            "/usr/local/bin/python3",
            "/usr/bin/python3"
        ])

        for path in candidates where fm.isExecutableFile(atPath: path) {
            if probePython(path, appRoot: appRoot) {
                try? fm.createDirectory(
                    at: cacheFile.deletingLastPathComponent(),
                    withIntermediateDirectories: true
                )
                try? path.write(to: cacheFile, atomically: true, encoding: .utf8)
                return path
            }
        }
        return "/Library/Frameworks/Python.framework/Versions/3.14/bin/python3"
    }

    private static func probePython(_ pythonPath: String, appRoot: URL) -> Bool {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/arch")
        p.arguments = ["-arm64", pythonPath, "-c", "import numpy, sounddevice, anm2.bridge.server"]
        p.currentDirectoryURL = appRoot
        var env = ProcessInfo.processInfo.environment
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONPATH"] = appRoot.path
        p.environment = env
        p.standardOutput = FileHandle.nullDevice
        p.standardError = FileHandle.nullDevice
        do {
            try p.run()
            p.waitUntilExit()
            return p.terminationStatus == 0
        } catch {
            return false
        }
    }
}
