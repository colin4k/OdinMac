// Included in a disposable copy of samloader-odin 3.0.0's private test module.
// Synthetic data only. No USB backend or caller-supplied partitions.
#[test]
fn odinmac_xbl_transport() {
    // Sparse fixture: only these rows describe the observed duplicate layout.
    // Boot, USERDATA and other marker rows are synthetic.
    // lz4_compress uses its own executor to parse each frame header.
    let (xbl, _) = lz4_compress(&[1u8; 4096]);
    let (config, _) = lz4_compress(&[2u8; 4096]);
    for (reverse, csc, skip) in [
        (false, true, false),
        (true, true, false),
        (false, false, false),
        (false, true, true),
        (false, false, true),
    ] {
        futures::executor::block_on(async {
            let mut pit = vec![0u8; 16384];
            pit[0..4].copy_from_slice(&0x12349876u32.to_le_bytes());
            pit[4..8].copy_from_slice(&87u32.to_le_bytes());
            let mut pair = [(38, 39, 1), (40, 41, 2)];
            if reverse { pair.reverse(); }
            for i in 0..87 {
                let (id, lun, start, count, part, name): (u32,u32,u32,u32,&str,&str) = match i {
                    40 | 44 => {
                        let (id, _, lun) = pair[(i-40)/4];
                        (id, lun, 6, 1024, "XBL", "xbl.elf")
                    }
                    41 | 45 => {
                        let (_, id, lun) = pair[(i-41)/4];
                        (id, lun, 1030, 64, "XBL_CONFIG", "xbl_config.elf")
                    }
                    72 => (66, 0, 9482, 16, "VBMETA", "vbmeta.img"),
                    11 => (26, 0, 500, 16, "VBMETA_SAMSUNG", "vbmeta_samsung.img"),
                    12 => (36, 0, 550, 16, "USERDATA", "userdata.img"),
                    13 => (101, 0, 600, 16, "BOOT", "boot.img"),
                    _ => (200+i as u32, 0, 0, 0, "", ""),
                };
                let row = &mut pit[28+i*132..28+(i+1)*132];
                for (j, word) in [0,8,id,5,1,start,count,lun,0].iter().enumerate() {
                    row[4*j..4*j+4].copy_from_slice(&word.to_le_bytes());
                }
                row[36..36+part.len()].copy_from_slice(part.as_bytes());
                row[68..68+name.len()].copy_from_slice(name.as_bytes());
            }
            let mut profile = crate::usb::DeviceProfile::sm_f968b();
            profile.protocol_version = 2;
            profile.lz4_supported = true;
            profile.supports_dynamic_partition = false;
            profile.usb_product_name = Some("SM8250".into());
            profile.default_pit = pit.clone();
            let backend = MockBackend::with_profile(profile);
            let events = backend.event_log();
            let session = mock_session(backend).await;
            assert_eq!(session.bootloader_protocol_version(), 2);
            assert!(session.is_lz4_supported());
            let bl = build_tar(&[
                ("xbl.elf.lz4", &xbl), ("xbl_config.elf.lz4", &config),
                ("vbmeta.img", b"BL marker"),
            ]);
            let ap = build_tar(&[
                ("boot.img", b"boot marker"), ("vbmeta.img", b"AP marker"),
                ("vbmeta_samsung.img", b"secondary marker"), ("userdata.img", b"userdata"),
            ]);
            let extra = if csc {
                build_tar(&[("synthetic.pit", &pit[..12024])])
            } else {
                build_tar(&[("meta-data/download-list.txt",
                             b"xbl.elf\nxbl_config.elf\nboot.img\nvbmeta.img\n")])
            };
            let request = FlashRequest::new().packages([
                ("BL.tar", Cursor::new(bl.as_slice())),
                ("AP.tar", Cursor::new(ap.as_slice())),
                (if csc {"CSC.tar"} else {"HOME_CSC.tar"}, Cursor::new(extra.as_slice())),
            ]);
            let request = if skip {request.skip(&["XBL","XBL_CONFIG"])} else {request};
            request.run(session).await.unwrap();
            let log = events.lock().unwrap();
            let mut ids = Vec::new();
            let mut pit_ops = Vec::new();
            for e in log.iter() {
                match e {
                    MockEvent::PitFlash => pit_ops.push("write"),
                    MockEvent::PitDump => pit_ops.push("read"),
                    MockEvent::NandErase => panic!("unexpected erase"),
                    MockEvent::Slice {partition_id, data, last, ..} => {
                        assert!(*last);
                        ids.push(*partition_id);
                        if *partition_id == 66 { assert_eq!(data.as_slice(), b"AP marker"); }
                    }
                    _ => {}
                }
            }
            println!("ODINMAC v2 reverse={reverse} csc={csc} skip={skip} pit={pit_ops:?} ids={ids:?}");
            let mut expected = if skip {vec![]} else if reverse {vec![40,41]} else {vec![38,39]};
            expected.extend([101,66]);
            if csc { expected.extend([26,36]); }
            assert_eq!(ids, expected);
            assert_eq!(pit_ops, if csc {vec!["write","read"]} else {vec!["read"]});
        });
    }
}
