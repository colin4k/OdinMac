import Foundation
import SwiftUI
import AppKit
import Combine

@MainActor
final class FlashViewModel: ObservableObject {
    @Published var config  = FlashConfiguration()
    @Published private(set) var deviceInfo: DeviceInfo?
    @Published private(set) var isDeviceConnected = false
    @Published private(set) var logs: [LogEntry] = []
    @Published private(set) var flashState: FlashState = .idle
    @Published private(set) var overallProgress: Double = 0

    @Published var transport: OdinTransport = .auto
    @Published private(set) var probing = false
    @Published private(set) var devicePIT: PITTable?
    @Published private(set) var pitBytes: Data?
    @Published private(set) var probeStatus = "Use a fresh Download Mode session for each operation."

    let adb    = ADBManager()
    let magisk = MagiskManager()
    let heimdall = HeimdallManager()
    let flasher: FirmwareFlasher

    @Published private(set) var heimdallAvailable = true

    private let usb: USBDeviceManager
    private var cancellables = Set<AnyCancellable>()

    var isFlashing: Bool {
        switch flashState {
        case .idle, .success, .failed, .cancelled: return false
        default: return true
        }
    }
    var canFlash: Bool { isDeviceConnected && config.hasAnyFile && !isFlashing && !probing && heimdallAvailable }

    init() {
        flasher = FirmwareFlasher(heimdall: heimdall)
        usb = USBDeviceManager(heimdall: heimdall)
        heimdallAvailable = heimdall.isAvailable

        config.objectWillChange.sink { [weak self] _ in
            self?.objectWillChange.send()
        }.store(in: &cancellables)
        config.onLog = { [weak self] msg, level in
            Task { @MainActor in self?.appendLog(msg, level: level) }
        }

        flasher.onLog = { [weak self] msg, level in
            Task { @MainActor in self?.appendLog(msg, level: level) }
        }
        flasher.$state
            .receive(on: DispatchQueue.main)
            .assign(to: &$flashState)
        flasher.$overallProgress
            .receive(on: DispatchQueue.main)
            .assign(to: &$overallProgress)

        magisk.onLog = { [weak self] msg, level in
            Task { @MainActor in self?.appendLog(msg, level: level) }
        }
        magisk.onPatchedBootReady = { [weak self] url in
            Task { @MainActor in
                self?.config.setFile(url, for: "AP")
                self?.appendLog("Patched boot loaded into AP slot: \(url.lastPathComponent)", level: .success)
            }
        }

        appendLog("OdinMac ready. Connect a Samsung device in Download Mode.", level: .info)
        appendLog("Download Mode: Vol Down + Bixby + Power  (older: Vol Down + Home + Power).", level: .info)
        if heimdall.isAvailable {
            appendLog("Flash engine: Heimdall \(heimdall.version)", level: .success)
        } else {
            appendLog("Heimdall engine not found inside the app. Rebuild with build.sh.", level: .error)
        }

        usb.startMonitoring { [weak self] connected in
            Task { @MainActor in
                self?.isDeviceConnected = connected
                if connected {
                    self?.appendLog("Samsung device connected in Download Mode!", level: .success)
                } else {
                    self?.appendLog("Device disconnected.", level: .warning)
                    self?.deviceInfo = nil
                    self?.devicePIT = nil
                    self?.pitBytes = nil
                }
            }
        }
        usb.$deviceInfo
            .receive(on: DispatchQueue.main)
            .assign(to: &$deviceInfo)

        // When a Samsung device is visible on USB but not yet in Download Mode,
        // log a hint so the user knows the cable/USB layer is working.
        usb.$usbBusPresent
            .removeDuplicates()
            .receive(on: DispatchQueue.main)
            .sink { [weak self] present in
                guard let self else { return }
                if present, !self.isDeviceConnected {
                    self.appendLog("Samsung device detected on USB bus — waiting for Download Mode response.", level: .info)
                }
            }
            .store(in: &cancellables)

        // Poll ADB app-wide so device details (model, bootloader status, …)
        // are available on every tab, not just the Root tab.
        adb.startPolling()
    }

    func probe(read: Bool) {
        guard !probing, !isFlashing else { return }
        probing = true
        devicePIT = nil
        pitBytes = nil
        probeStatus = read ? "Reading PIT…" : "Waiting for LOKE…"
        let output: (String) -> Void = { [weak self] line in
            Task { @MainActor in self?.appendLog(line) }
        }
        Task {
            defer { probing = false }
            do {
                let backend = try await heimdall.resolve(transport)
                if read {
                    let bytes: Data
                    if backend == .native { bytes = try await heimdall.nativePIT(onLine: output) }
                    else { bytes = try await heimdall.downloadPIT(onLine: output) }
                    let parsed = try PITParser.parse(bytes)
                    devicePIT = parsed
                    pitBytes = bytes
                    probeStatus = "\(backend.rawValue) • \(parsed.entryCount) partitions • \(bytes.count) bytes"
                } else {
                    guard backend == .native else { throw FlashError.unsafePlan("Handshake requires Native CDC.") }
                    try await heimdall.cdc("handshake", onLine: output)
                    probeStatus = "LOKE received. Re-enter Download Mode before reading PIT."
                }
                appendLog(probeStatus, level: .success)
            } catch {
                probeStatus = error.localizedDescription
                appendLog(probeStatus, level: .error)
            }
        }
    }

    func savePIT() {
        guard let bytes = pitBytes else { return }
        let panel = NSSavePanel()
        panel.nameFieldStringValue = "device.pit"
        guard panel.runModal() == .OK, let path = panel.url else { return }
        do { try bytes.write(to: path, options: .atomic); probeStatus = "Saved \(path.lastPathComponent)" }
        catch { probeStatus = error.localizedDescription }
    }

    func preview() {
        guard !probing, !isFlashing, config.hasAnyFile else { return }
        flashState = .gettingDeviceInfo
        flasher.startFlash(config: config, transport: .native, dryRun: true)
    }

    func startFlash() {
        guard canFlash else { return }
        appendLog("Starting flash process...", level: .info)
        flashState = .connecting
        flasher.startFlash(config: config, transport: transport)
    }

    func stopFlash() { flasher.cancel() }

    func reset() {
        config.reset()
        appendLog("Configuration reset.", level: .info)
    }

    func clearLogs() { logs.removeAll() }

    private func appendLog(_ message: String, level: LogLevel = .info) {
        logs.append(LogEntry(message, level: level))
        if logs.count > 500 { logs.removeFirst(logs.count - 500) }
    }
}
