// Test only. Synthetic metadata exercises duplicate names without a USB device.
import Foundation

@main
struct PITMappingTests {
    static func main() throws {
        let layout: [(String, String, UInt32, UInt32)] = [
            ("XBL", "xbl.elf", 38, 1), ("XBL_CONFIG", "xbl_config.elf", 39, 1),
            ("XBL", "xbl.elf", 40, 2), ("XBL_CONFIG", "xbl_config.elf", 41, 2),
            ("BOOT", "boot.img", 70, 0)
        ]
        var data = Data()
        func word(_ n: UInt32) {
            var v = n.littleEndian
            withUnsafeBytes(of: &v) { data.append(contentsOf: $0) }
        }
        func field(_ s: String) {
            data.append(contentsOf: s.utf8)
            data.append(Data(count: 32 - s.utf8.count))
        }
        word(0x12349876)
        word(UInt32(layout.count))
        data.append(Data(count: 20))
        for (name, file, id, offset) in layout {
            let row: [UInt32] = [0, 8, id, 5, 1, 6, 1024, offset, 0]
            for value in row { word(value) }
            field(name)
            field(file)
            field("")
        }
        let table = try PITParser.parse(data)
        precondition(table.ambiguousImages.count == 2)
        precondition(table.ambiguousImages["xbl.elf"]?.map(\.identifier) == [38, 40])
        precondition(table.ambiguousImages["xbl_config.elf"]?.map(\.fileOffset) == [1, 2])
        let inputs = ["XBL.ELF.lz4", "xbl_config.elf.lz4"]
        let reason = PITTable.mappingBlocker(inputs, table: table) ?? ""
        for id in 38...41 { precondition(reason.contains("ID \(id) ")) }
        precondition(PITTable.mappingBlocker(inputs, table: nil) != nil)
        precondition(PITTable.mappingBlocker(["boot.img.lz4"], table: table) == nil)
        precondition(PITTable.mappingBlocker(["boot.img.lz4"], table: nil) == nil)
        print("PIT ambiguity checks passed")
    }
}
