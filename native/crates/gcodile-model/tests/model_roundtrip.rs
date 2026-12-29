//! Integration tests for `gcodile-model`: shipped TOML profiles, finding codes, and golden `input.json` round-trips.
//!
//! Host-only: walks `tests/golden/` on disk, so it opts out of the `native/clippy.toml` I/O ban (ADR 0014).
#![allow(clippy::disallowed_types, clippy::disallowed_methods)]

use std::collections::BTreeMap;
use std::fs;
use std::path::Path;

use gcodile_model::{
    ALL_FINDING_CODES, CancelToken, CutDirection, DrawingPreview, Finding, JobSpec, LaserMotion,
    LaserSource, LibraryData, Machine, MachineKind, ModelError, Move, NeverCancel, OperationSpec,
    PathSet, PocketSpec, Point2, Polygon2D, PostContext, ProfileSide, ProfileSpec, Provenance,
    ProvenanceFlag, Region, Ring2D, Severity, SpindleControl, Stock, TabsSpec, Tool, ToolType,
    Toolpath, ToolpathPreview, TraceSpec, VCarveSpec, VEngraveSpec, VProfile, VerifiedFileSummary,
    canonical_code, format_g, is_known_code, mm, parse_machine_toml, parse_materials_toml,
    parse_tools_toml, round_to, vbit_usable_depth,
};
use serde_json::Value;

const SHAPEOKO_TOML: &str = include_str!("../../../../gcodile/data/machines/shapeoko-3-xxl.toml");
const CLOUDRAY_TOML: &str = include_str!("../../../../gcodile/data/machines/cloudray-mp60.toml");
const OMTECH_TOML: &str = include_str!("../../../../gcodile/data/machines/omtech-max1060.toml");
const MILL_TOOLS_TOML: &str = include_str!("../../../../gcodile/data/tools/mill.toml");
const MATERIALS_TOML: &str = include_str!("../../../../gcodile/data/tools/materials.toml");
const FINDINGS_SCHEMA_JSON: &str =
    include_str!("../../../../gcodile/data/schemas/findings.schema.json");

#[test]
fn parses_all_shipped_machine_profiles_and_provenance() {
    let (shapeoko, prov) = parse_machine_toml("shapeoko-3-xxl", SHAPEOKO_TOML).unwrap();
    assert_eq!(shapeoko.id, "shapeoko-3-xxl");
    assert_eq!(shapeoko.kind, MachineKind::Mill);
    assert_eq!(shapeoko.controller, "grbl");
    assert_eq!(shapeoko.work_area, vec![820.0, 820.0, 70.0]);
    let mill = shapeoko.as_mill().unwrap();
    assert_eq!(mill.tools, "mill");
    assert_eq!(mill.spindle_rpm, [4000, 25000]);
    assert_eq!(mill.spindle_control, SpindleControl::Manual);
    assert_eq!(mill.collets, vec![1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0]);
    assert!(mill.arcs);
    assert!(shapeoko.as_laser().is_err());

    assert_eq!(
        prov.get("mill.max_feed").and_then(|p| p.flag),
        Some(ProvenanceFlag::Estimate)
    );
    assert_eq!(
        prov.get("mill.arcs").and_then(|p| p.flag),
        Some(ProvenanceFlag::Verify)
    );
    assert!(prov.contains_key("work_area"));

    let (cloudray, cprov) = parse_machine_toml("cloudray-mp60", CLOUDRAY_TOML).unwrap();
    assert_eq!(cloudray.kind, MachineKind::Laser);
    assert!(cloudray.work_area.is_empty());
    let claser = cloudray.as_laser().unwrap();
    assert_eq!(claser.source, LaserSource::Fiber);
    assert!((claser.power_w - 60.0).abs() < 1e-9);
    assert_eq!(claser.motion, LaserMotion::Galvo);
    assert!(!claser.autofocus);
    assert!(cloudray.as_mill().is_err());
    assert!(!cprov.is_empty());

    let (omtech, oprov) = parse_machine_toml("omtech-max1060", OMTECH_TOML).unwrap();
    assert_eq!(omtech.kind, MachineKind::Laser);
    assert_eq!(omtech.work_area, vec![1000.0, 600.0]);
    let olaser = omtech.as_laser().unwrap();
    assert_eq!(olaser.source, LaserSource::Co2);
    assert!((olaser.power_w - 100.0).abs() < 1e-9);
    assert!(olaser.autofocus);
    assert!(!oprov.is_empty());
}

#[test]
fn parses_shipped_tools_and_materials_and_strips_metadata() {
    let (tools, tprov) = parse_tools_toml(MILL_TOOLS_TOML).unwrap();
    assert!(!tools.contains_key("schema"));
    assert!(!tools.contains_key("provenance"));
    assert!(tools.len() >= 9);
    assert!(!tprov.is_empty());

    let flat4 = tools.get("flat-4mm-2f").unwrap();
    assert_eq!(flat4.id, "flat-4mm-2f");
    assert_eq!(flat4.tool_type, ToolType::Flat);
    assert!((flat4.radius() - 2.0).abs() < 1e-9);
    assert!(flat4.owned);
    let wood = flat4.preset("wood").unwrap();
    assert_eq!(wood.rpm, 24000);
    assert!((wood.feed - 1000.0).abs() < 1e-9);
    assert!(matches!(
        flat4.preset("titanium"),
        Err(ModelError::UnknownName(_))
    ));

    let v60 = tools.get("v-60deg-1f").unwrap();
    let vp = VProfile::from_tool(v60).unwrap();
    assert_eq!(vp.tool_id, "v-60deg-1f");
    assert!((vp.r0() - 0.1).abs() < 1e-9);
    assert!((vp.usable_depth() - vbit_usable_depth(v60)).abs() < 1e-12);
    assert!((vp.radius_at_depth(0.0) - 0.1).abs() < 1e-9);
    assert!(vp.depth_for_width(1.0) > 0.0);
    assert_eq!(vp.depth_for_width(0.1), 0.0);

    // Non-vbit fails with VBIT_TIP_UNSUPPORTED
    let err = VProfile::from_tool(flat4).unwrap_err();
    assert!(matches!(
        err,
        ModelError::Input { ref code, .. } if code == "VBIT_TIP_UNSUPPORTED"
    ));

    let (materials, mprov) = parse_materials_toml(MATERIALS_TOML).unwrap();
    assert!(!materials.contains_key("schema"));
    assert!(!materials.contains_key("provenance"));
    assert_eq!(materials.len(), 2);
    assert!(!mprov.is_empty());

    let multiplex = materials.get("multiplex").unwrap();
    assert_eq!(multiplex.preset, "wood");
    assert!(multiplex.in_stock(8.02));
    assert!(!multiplex.in_stock(12.0));
    assert_eq!(multiplex.sheet, [600.0, 1000.0]);

    let stock = Stock {
        size_x: 100.0,
        size_y: 80.0,
        thickness: 12.0,
        material: "multiplex".to_owned(),
        origin: [0.0, 0.0],
    };
    assert_eq!(stock.resolve_preset(&materials), "wood");
    assert_eq!(stock.bounds(), (0.0, 0.0, 100.0, 80.0));
    assert_eq!(stock.zero(), "front-left stock corner");

    let shifted = Stock {
        origin: [2.5, 3.0],
        ..stock.clone()
    };
    assert_eq!(shifted.bounds(), (-2.5, -3.0, 97.5, 77.0));
    assert!(shifted.zero().contains("2.5 mm right of and 3 mm behind"));
    assert!(!shifted.zero().contains('('));
    assert_eq!(mm(-0.0001, 2), "0");
    assert_eq!(mm(1.250, 3), "1.25");
}

#[test]
fn mill_profile_without_dialect_is_grbl_in_toml_and_json() {
    let (shapeoko, _) = parse_machine_toml("shapeoko-3-xxl", SHAPEOKO_TOML).unwrap();
    assert_eq!(shapeoko.as_mill().unwrap().dialect, "grbl");

    // TOML: the shipped profile without its `dialect` line (a profile older than ADR 0013)
    assert!(SHAPEOKO_TOML.contains("\ndialect = \"grbl\""));
    let older = SHAPEOKO_TOML.replacen("\ndialect = \"grbl\"", "\n# no dialect", 1);
    let (machine, _) = parse_machine_toml("shapeoko-3-xxl", &older).unwrap();
    assert_eq!(machine.as_mill().unwrap().dialect, "grbl");
    assert_eq!(machine, shapeoko);

    // JSON: a Machine whose `mill` object has no `dialect` key
    let mut json = serde_json::to_value(&shapeoko).unwrap();
    let mill = json["mill"].as_object_mut().expect("a mill object");
    assert_eq!(
        mill.remove("dialect"),
        Some(Value::String("grbl".to_owned()))
    );
    let back: Machine = serde_json::from_value(json).unwrap();
    assert_eq!(back.as_mill().unwrap().dialect, "grbl");
    assert_eq!(back, shapeoko);
    // a named dialect is kept as written
    let mut named = serde_json::to_value(&shapeoko).unwrap();
    named["mill"]["dialect"] = Value::String("other".to_owned());
    let other: Machine = serde_json::from_value(named).unwrap();
    assert_eq!(other.as_mill().unwrap().dialect, "other");
}

#[test]
fn rejects_unsupported_schema_and_mismatched_machine_kind() {
    let bad_schema = SHAPEOKO_TOML.replace("schema = 1", "schema = 99");
    assert!(matches!(
        parse_machine_toml("shapeoko-3-xxl", &bad_schema),
        Err(ModelError::InvalidProfile(_))
    ));

    let bad_kind = r#"
schema = 1
title = "Broken"
kind = "mill"
controller = "grbl"
software = "CNCjs"
work_area = [100, 100, 50]
"#;
    assert!(matches!(
        parse_machine_toml("broken", bad_kind),
        Err(ModelError::Input { .. })
    ));
}

#[test]
fn finding_codes_match_shipped_findings_schema() {
    let schema: Value = serde_json::from_str(FINDINGS_SCHEMA_JSON).unwrap();
    let expected = schema
        .get("x-finding-codes")
        .and_then(Value::as_object)
        .expect("x-finding-codes object in findings.schema.json");

    let actual: BTreeMap<&str, &str> = ALL_FINDING_CODES.iter().copied().collect();
    assert_eq!(
        actual.len(),
        ALL_FINDING_CODES.len(),
        "duplicate canonical codes"
    );
    assert_eq!(actual.len(), expected.len());

    for (code, legacy_val) in expected {
        let legacy = legacy_val.as_str().unwrap();
        assert_eq!(actual.get(code.as_str()).copied(), Some(legacy));
        assert!(is_known_code(code));
        assert_eq!(canonical_code(code), code);
        if !legacy.is_empty() {
            assert_eq!(canonical_code(legacy), code);
        }
    }
    assert!(!is_known_code("not.a.code"));
    assert_eq!(canonical_code("not.a.code"), "not.a.code");
}

#[test]
fn roundtrips_all_golden_input_json_files() {
    let golden_root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../tests/golden");
    let manifest: Value =
        serde_json::from_str(&fs::read_to_string(golden_root.join("manifest.json")).unwrap())
            .unwrap();
    let mut expected_cases: Vec<String> = manifest["cases"]
        .as_array()
        .expect("manifest.json has a cases list")
        .iter()
        .map(|c| c.as_str().unwrap().to_owned())
        .collect();
    expected_cases.sort();
    assert!(!expected_cases.is_empty());

    let mut on_disk = Vec::new();
    for entry in fs::read_dir(&golden_root).expect("tests/golden directory exists") {
        let path = entry.unwrap().path();
        if path.is_dir() {
            on_disk.push(path.file_name().unwrap().to_str().unwrap().to_owned());
        }
    }
    on_disk.sort();
    assert_eq!(
        on_disk, expected_cases,
        "golden case folders differ from manifest.json"
    );

    let mut cases = Vec::new();
    for case in &expected_cases {
        let input_path = golden_root.join(case).join("input.json");
        assert!(
            input_path.is_file(),
            "golden case {case} missing input.json"
        );
        cases.push(input_path);
    }

    let mut seen_kinds = BTreeMap::<&'static str, usize>::new();
    for input_path in &cases {
        let raw = fs::read_to_string(input_path).unwrap();
        let original_val: Value = serde_json::from_str(&raw).unwrap();
        let job: JobSpec = serde_json::from_str(&raw)
            .unwrap_or_else(|e| panic!("failed to deserialize {input_path:?}: {e}"));

        for op in &job.operations {
            let tag = match op {
                OperationSpec::Profile(_) => "profile",
                OperationSpec::Pocket(_) => "pocket",
                OperationSpec::Trace(_) => "trace",
                OperationSpec::Vcarve(_) => "vcarve",
                OperationSpec::Vengrave(_) => "vengrave",
            };
            *seen_kinds.entry(tag).or_default() += 1;
        }

        let roundtripped_val = serde_json::to_value(&job).unwrap();
        assert_eq!(
            roundtripped_val, original_val,
            "JSON mismatch on round-trip of {input_path:?}"
        );

        let re_parsed: JobSpec = serde_json::from_value(roundtripped_val).unwrap();
        assert_eq!(re_parsed, job);
    }

    for expected_kind in ["profile", "pocket", "trace", "vcarve", "vengrave"] {
        assert!(
            seen_kinds.get(expected_kind).copied().unwrap_or(0) > 0,
            "golden corpus did not cover operation kind {expected_kind}"
        );
    }
}

#[test]
fn roundtrips_all_model_types_and_cancel_token() {
    let (machine, _) = parse_machine_toml("shapeoko-3-xxl", SHAPEOKO_TOML).unwrap();
    let (tools, _) = parse_tools_toml(MILL_TOOLS_TOML).unwrap();
    let (materials, _) = parse_materials_toml(MATERIALS_TOML).unwrap();
    let tool = tools.get("v-60deg-1f").unwrap().clone();

    let ring = Ring2D {
        points: vec![
            Point2::new(0.0, 0.0),
            Point2::new(40.0, 0.0),
            Point2::new(40.0, 30.0),
            Point2::new(0.0, 30.0),
        ],
    };
    let poly = Polygon2D {
        outer: ring,
        holes: vec![],
    };
    let region = Region {
        polygons: vec![poly.clone()],
    };
    let paths = PathSet {
        lines: vec![vec![Point2::new(5.0, 5.0), Point2::new(35.0, 5.0)]],
    };
    let stock = Stock {
        size_x: 100.0,
        size_y: 80.0,
        thickness: 12.0,
        material: "multiplex".to_owned(),
        origin: [2.0, 3.0],
    };
    let finding = Finding {
        level: Severity::Warning,
        text: "removes 1.00 mm at once".to_owned(),
        code: "check.cut.too_deep".to_owned(),
        value: Some(1.0),
    };
    assert_eq!(finding.to_string(), "[WARNING] removes 1.00 mm at once");

    let rapid = Move::at(Point2::new(10.0, 20.0), 5.0, None);
    let cut = Move::at(Point2::new(10.0, 20.0), -1.5, Some(800.0));
    assert!(rapid.is_rapid());
    assert!(!cut.is_rapid());

    let toolpath = Toolpath {
        tool_id: tool.id.clone(),
        rpm: 18000,
        moves: vec![rapid, cut],
        label: "carve".to_owned(),
        findings: vec![finding.clone()],
    };
    let post_ctx = PostContext {
        job_name: "sample".to_owned(),
        machine: machine.clone(),
        stock: stock.clone(),
        tool: tool.clone(),
        air_frame: true,
        arcs: true,
        precision: 5,
    };
    let lib = LibraryData {
        machine,
        tools,
        materials,
    };
    let prov = Provenance {
        note: "mm/min, ESTIMATE".to_owned(),
        flag: Some(ProvenanceFlag::Estimate),
    };
    let summary = VerifiedFileSummary {
        name: "sign.nc".to_owned(),
        tool_id: tool.id.clone(),
        rpm: 18000,
        minutes: 4.2,
        findings: vec![finding],
    };
    let draw_prev = DrawingPreview {
        stock: stock.clone(),
        shapes: vec![("outer".to_owned(), region.clone())],
    };
    let tp_prev = ToolpathPreview {
        tool_id: tool.id,
        moves: vec![rapid, cut],
    };
    let job = JobSpec {
        name: "all-ops".to_owned(),
        machine_id: "shapeoko-3-xxl".to_owned(),
        stock,
        operations: vec![
            OperationSpec::Profile(ProfileSpec {
                shape: poly,
                tool: "flat-4mm-2f".to_owned(),
                depth: 12.8,
                side: ProfileSide::Outside,
                direction: CutDirection::Climb,
                stepdown: None,
                feed: None,
                plunge: None,
                rpm: None,
                tabs: Some(TabsSpec::default()),
                ramp_length: 10.0,
                label: "outer".to_owned(),
            }),
            OperationSpec::Pocket(PocketSpec {
                shape: region.clone(),
                tool: "flat-4mm-2f".to_owned(),
                depth: 4.0,
                stepover: 0.4,
                stepdown: None,
                feed: None,
                plunge: None,
                rpm: None,
                ramp_length: 10.0,
                label: "tray".to_owned(),
                direction: CutDirection::Climb,
                link_clearance: 0.2,
                open_edges: true,
                clearance: Some(region.clone()),
            }),
            OperationSpec::Trace(TraceSpec {
                lines: paths.clone(),
                tool: "flat-2mm-2f".to_owned(),
                depth: 1.0,
                stepdown: None,
                feed: None,
                plunge: None,
                rpm: None,
                label: "score".to_owned(),
            }),
            OperationSpec::Vcarve(VCarveSpec {
                region: region.clone(),
                open_lines: PathSet { lines: vec![] },
                tool: "v-60deg-1f".to_owned(),
                max_depth: 2.5,
                reference_z: 0.0,
                stepdown: None,
                feed: None,
                plunge: None,
                rpm: None,
                label: "title".to_owned(),
                clearing: vec!["flat-4mm-2f".to_owned()],
                ridge: 0.05,
                clear_floor: true,
            }),
            OperationSpec::Vengrave(VEngraveSpec {
                region,
                open_lines: paths,
                tool: "v-60deg-1f".to_owned(),
                width: Some(1.2),
                max_depth: Some(2.0),
                stepdown: None,
                feed: None,
                plunge: None,
                rpm: None,
                label: "border".to_owned(),
            }),
        ],
        notes: vec!["check zero".to_owned()],
        air_frame: false,
        arcs: true,
        tool_order: vec!["flat-4mm-2f".to_owned()],
    };

    fn assert_json_roundtrip<T>(value: &T)
    where
        T: serde::Serialize + serde::de::DeserializeOwned + PartialEq + std::fmt::Debug,
    {
        let json = serde_json::to_string(value).unwrap();
        let back: T = serde_json::from_str(&json).unwrap();
        assert_eq!(&back, value);
    }

    assert_json_roundtrip(&toolpath);
    assert_json_roundtrip(&post_ctx);
    assert_json_roundtrip(&lib);
    assert_json_roundtrip(&prov);
    assert_json_roundtrip(&summary);
    assert_json_roundtrip(&draw_prev);
    assert_json_roundtrip(&tp_prev);
    assert_json_roundtrip(&job);

    let cancel = NeverCancel;
    assert!(!cancel.is_cancelled());
}

#[test]
fn rejects_unknown_keys_like_the_schema() {
    // A typo `tab` instead of `tabs` on a profile operation.
    let profile_typo = r#"{"kind": "profile", "shape": {"outer": {"points": []}, "holes": []},
        "tool": "flat-4mm-2f", "depth": 6.8, "tab": {"count": 4, "width": 6, "height": 1.5}}"#;
    let err = serde_json::from_str::<OperationSpec>(profile_typo).unwrap_err();
    assert!(err.to_string().contains("unknown field `tab`"), "{err}");
    let err = serde_json::from_str::<ProfileSpec>(
        r#"{"shape": {"outer": {"points": []}, "holes": []}, "tool": "t", "depth": 1, "tab": null}"#,
    )
    .unwrap_err();
    assert!(err.to_string().contains("unknown field `tab`"), "{err}");

    for (json, field) in [
        (r#"{"x": 0, "y": 0, "z": 1, "fed": 100}"#, "fed"),
        (
            r#"{"size_x": 1, "size_y": 1, "thickness": 1, "orign": [0, 0]}"#,
            "orign",
        ),
        (
            r#"{"count": 2, "width": 6, "height": 1.5, "depth": 1}"#,
            "depth",
        ),
        (
            r#"{"outer": {"points": [], "closed": true}, "holes": []}"#,
            "closed",
        ),
        (
            r#"{"level": "INFO", "text": "x", "severity": "INFO"}"#,
            "severity",
        ),
    ] {
        let err = match field {
            "fed" => serde_json::from_str::<Move>(json).map(|_| ()).unwrap_err(),
            "orign" => serde_json::from_str::<Stock>(json).map(|_| ()).unwrap_err(),
            "depth" => serde_json::from_str::<TabsSpec>(json)
                .map(|_| ())
                .unwrap_err(),
            "closed" => serde_json::from_str::<Polygon2D>(json)
                .map(|_| ())
                .unwrap_err(),
            _ => serde_json::from_str::<Finding>(json)
                .map(|_| ())
                .unwrap_err(),
        };
        assert!(
            err.to_string()
                .contains(&format!("unknown field `{field}`")),
            "{err}"
        );
    }

    let job_typo = r#"{"name": "j", "machine_id": "m", "stock": {"size_x": 1, "size_y": 1,
        "thickness": 1}, "operations": [], "air_fram": true}"#;
    assert!(serde_json::from_str::<JobSpec>(job_typo).is_err());

    let machine_typo = SHAPEOKO_TOML.replacen("safe_z = 5.0", "safe_z = 5.0\nsafe_zz = 1.0", 1);
    assert_ne!(machine_typo, SHAPEOKO_TOML);
    let err = parse_machine_toml("shapeoko-3-xxl", &machine_typo).unwrap_err();
    assert!(err.to_string().contains("safe_zz"), "{err}");
}

#[test]
fn rejects_values_outside_the_schema_enums() {
    let bad_side = r#"{"kind": "profile", "shape": {"outer": {"points": []}, "holes": []},
        "tool": "t", "depth": 1, "side": "outer"}"#;
    assert!(serde_json::from_str::<OperationSpec>(bad_side).is_err());
    let bad_direction = bad_side.replace(r#""side": "outer""#, r#""direction": "Climb""#);
    assert!(serde_json::from_str::<OperationSpec>(&bad_direction).is_err());
    let bad_kind = bad_side.replace(r#""kind": "profile""#, r#""kind": "drill""#);
    assert!(serde_json::from_str::<OperationSpec>(&bad_kind).is_err());

    assert!(serde_json::from_str::<ToolType>(r#""vbit""#).is_ok());
    assert!(serde_json::from_str::<ToolType>(r#""v-bit""#).is_err());
    assert!(serde_json::from_str::<SpindleControl>(r#""gcode""#).is_ok());
    assert!(serde_json::from_str::<SpindleControl>(r#""auto""#).is_err());
    assert!(serde_json::from_str::<LaserSource>(r#""CO2""#).is_err());
    assert!(serde_json::from_str::<LaserMotion>(r#""galvo""#).is_ok());
    assert!(serde_json::from_str::<MachineKind>(r#""router""#).is_err());
    assert!(serde_json::from_str::<ProvenanceFlag>(r#""verify""#).is_err());
    assert!(serde_json::from_str::<Severity>(r#""error""#).is_err());

    let bad_tool =
        r#"{"id": "t", "type": "conical", "diameter": 6, "flutes": 1, "flute_length": 5}"#;
    assert!(serde_json::from_str::<Tool>(bad_tool).is_err());
    assert!(
        serde_json::from_str::<Machine>(
            r#"{"id": "m", "title": "M", "kind": "plasma", "controller": "grbl",
                "software": "x", "work_area": []}"#
        )
        .is_err()
    );

    let bad_spindle = SHAPEOKO_TOML.replace(
        r#"spindle_control = "manual""#,
        r#"spindle_control = "automatic""#,
    );
    assert_ne!(bad_spindle, SHAPEOKO_TOML);
    assert!(parse_machine_toml("shapeoko-3-xxl", &bad_spindle).is_err());
    let bad_flag = SHAPEOKO_TOML.replacen(r#"flag = "ESTIMATE""#, r#"flag = "GUESS""#, 1);
    assert_ne!(bad_flag, SHAPEOKO_TOML);
    assert!(matches!(
        parse_machine_toml("shapeoko-3-xxl", &bad_flag),
        Err(ModelError::InvalidProfile(_))
    ));
    // A provenance entry holds only `note` (a string) and `flag`, like `Provenance` in JSON.
    let bad_key = SHAPEOKO_TOML.replacen(r#"flag = "ESTIMATE""#, r#"flg = "ESTIMATE""#, 1);
    assert_ne!(bad_key, SHAPEOKO_TOML);
    assert!(matches!(
        parse_machine_toml("shapeoko-3-xxl", &bad_key),
        Err(ModelError::InvalidProfile(ref m)) if m.contains("unknown field \"flg\"")
    ));
    let bad_note = SHAPEOKO_TOML.replacen(
        r#"note = "mm/min, ESTIMATE: any feed above this is an error""#,
        "note = 3",
        1,
    );
    assert_ne!(bad_note, SHAPEOKO_TOML);
    assert!(matches!(
        parse_machine_toml("shapeoko-3-xxl", &bad_note),
        Err(ModelError::InvalidProfile(ref m)) if m.contains("note must be a string")
    ));

    // TabsSpec.count has "minimum": 1 in model.schema.json.
    assert!(serde_json::from_str::<TabsSpec>(r#"{"count": 1}"#).is_ok());
    let err = serde_json::from_str::<TabsSpec>(r#"{"count": 0}"#).unwrap_err();
    assert!(err.to_string().contains("at least 1"), "{err}");

    // Finding codes: a registered canonical code, a registered legacy alias (kept verbatim, as Python's
    // `InputError.finding()` still emits "INPUT", ADR 0010) or "", never a free string.
    let finding = |code: &str| {
        serde_json::from_str::<Finding>(&format!(
            r#"{{"level": "ERROR", "text": "x", "code": "{code}"}}"#
        ))
    };
    assert!(finding("").is_ok());
    assert!(finding("check.cut.too_deep").is_ok());
    for legacy in [
        "UNCHECKED_CODE",
        "CUT_TOO_DEEP",
        "INPUT",
        "VBIT_TIP_UNSUPPORTED",
    ] {
        assert_eq!(finding(legacy).unwrap().code, legacy);
    }
    assert!(finding("check.made.up").is_err());
    assert!(finding("NOT_A_CODE").is_err());

    for (text, value) in [
        ("outside", ProfileSide::Outside),
        ("inside", ProfileSide::Inside),
        ("on", ProfileSide::On),
    ] {
        assert_eq!(
            serde_json::to_string(&value).unwrap(),
            format!("\"{text}\"")
        );
        assert_eq!(ProfileSide::parse(text), Some(value));
    }
}

#[test]
fn stock_zero_matches_python_round_and_g_format() {
    // Expected strings are Python's f"{round(v, 2):g}".
    for (v, expected) in [
        (0.0, "0"),
        (-0.001, "-0"),
        (0.001, "0"),
        (12.50, "12.5"),
        (-3.25, "-3.25"),
        (2.675, "2.67"),
        (0.125, "0.12"),
        (0.375, "0.38"),
        (1.005, "1"),
        (100.0, "100"),
        (2.0, "2"),
        (0.05, "0.05"),
        (123456.0, "123456"),
        (1234567.891, "1.23457e+06"),
    ] {
        assert_eq!(format_g(round_to(v, 2)), expected, "value {v}");
    }
    assert_eq!(format_g(0.0001), "0.0001");
    assert_eq!(format_g(0.00001), "1e-05");

    let stock = |ox: f64, oy: f64| Stock {
        size_x: 100.0,
        size_y: 80.0,
        thickness: 6.0,
        material: "wood".to_owned(),
        origin: [ox, oy],
    };
    assert_eq!(stock(0.0, 0.0).zero(), "front-left stock corner");
    assert_eq!(stock(1e-10, -1e-10).zero(), "front-left stock corner");
    assert_eq!(
        stock(12.50, -3.25).zero(),
        "front-left corner of the cut's outer edge, where the cutter reaches furthest left and \
         front; 12.5 mm right of and -3.25 mm behind the stock's front-left corner"
    );
    assert!(
        stock(-0.001, 2.0)
            .zero()
            .ends_with("; -0 mm right of and 2 mm behind the stock's front-left corner")
    );
}
