//! Protocol v3 in Rust: strict JSON, ids, error codes, cancel, dispatch (the rules of `gcodile/engine/serve.py` and
//! `transport.py`).

use gcodile_protocol::{
    CancelFlag, Context, ErrorObject, Incoming, MethodError, Outcome, ProgressNote, Registry,
    RequestId, encode_error, encode_progress, encode_result, exit_for_error, input_digest,
    parse_line, parse_strict,
};

fn reply(line: &str) -> (String, ErrorObject) {
    match parse_line(line.as_bytes()) {
        Incoming::Reply(id, e) => (id.json().to_owned(), e),
        other => panic!("not a reply: {other:?}"),
    }
}

#[test]
fn strict_json_refuses_nan_and_infinity() {
    for bad in [
        "NaN",
        "Infinity",
        "-Infinity",
        "{\"a\": NaN}",
        "[1, Infinity]",
        "{\"a\": 1e999}",
        "{",
    ] {
        assert!(parse_strict(bad).is_err(), "{bad}");
    }
    assert!(parse_strict("{\"a\": [1, 2.5, null, \"x\"]}").is_ok());
    let (id, e) = reply("{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"m\",\"params\":{\"x\":NaN}}");
    assert_eq!((id.as_str(), e.code), ("null", -32700));
    assert!(e.message.starts_with("not JSON: "), "{}", e.message);
}

#[test]
fn ids_are_strings_integers_or_null() {
    for good in ["1", "-3", "\"a\"", "null", "\"\""] {
        let line = format!("{{\"jsonrpc\":\"2.0\",\"id\":{good},\"method\":\"m\"}}");
        match parse_line(line.as_bytes()) {
            Incoming::Request(r) => assert_eq!(r.id.json(), good),
            other => panic!("{good}: {other:?}"),
        }
    }
    for bad in ["1.5", "true", "[1]", "{}", "1.0"] {
        let line = format!("{{\"jsonrpc\":\"2.0\",\"id\":{bad},\"method\":\"m\"}}");
        let (id, e) = reply(&line);
        assert_eq!((id.as_str(), e.code), ("null", -32600), "{bad}");
        assert_eq!(e.message, "id must be a string, an integer or null");
    }
}

#[test]
fn malformed_messages_get_invalid_request_with_their_id_or_are_ignored() {
    let (id, e) = reply("[1, 2]");
    assert_eq!((id.as_str(), e.code), ("null", -32600));
    let (id, e) = reply("{\"id\": 7, \"method\": \"m\"}");
    assert_eq!((id.as_str(), e.code), ("7", -32600));
    let (id, _) = reply("{\"jsonrpc\":\"2.0\",\"id\":\"a\",\"method\":\"m\",\"params\":3}");
    assert_eq!(id, "\"a\"");
    let (_, e) = reply("{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"m\",\"out_dir\":4}");
    assert_eq!(e.message, "out_dir must be a folder path as text");
    // a notification that is no request is never answered
    assert_eq!(
        parse_line(b"{\"jsonrpc\":\"2.0\",\"method\":5}"),
        Incoming::Ignored
    );
    assert_eq!(parse_line(b"{\"method\":\"x\"}"), Incoming::Ignored);
    assert_eq!(
        parse_line(b"{\"jsonrpc\":\"2.0\",\"method\":\"other\",\"params\":{}}"),
        Incoming::Ignored
    );
    assert_eq!(parse_line(b"  \n"), Incoming::Blank);
}

#[test]
fn cancel_is_a_notification_with_an_id() {
    let got = parse_line(b"{\"jsonrpc\":\"2.0\",\"method\":\"$/cancel\",\"params\":{\"id\":3}}");
    assert_eq!(got, Incoming::Cancel(parse_id("3")));
    let got =
        parse_line(b"{\"jsonrpc\":\"2.0\",\"method\":\"$/cancel\",\"params\":{\"id\":\"a\"}}");
    assert_eq!(got, Incoming::Cancel(parse_id("\"a\"")));
    // as serve.py: no id in the params reads as null
    let got = parse_line(b"{\"jsonrpc\":\"2.0\",\"method\":\"$/cancel\",\"params\":{}}");
    assert_eq!(got, Incoming::Cancel(RequestId::null()));
    // a float id cancels nothing
    let got = parse_line(b"{\"jsonrpc\":\"2.0\",\"method\":\"$/cancel\",\"params\":{\"id\":1.5}}");
    assert_eq!(got, Incoming::Ignored);
}

fn parse_id(text: &str) -> RequestId {
    match parse_line(format!("{{\"jsonrpc\":\"2.0\",\"id\":{text},\"method\":\"m\"}}").as_bytes()) {
        Incoming::Request(r) => r.id,
        other => panic!("{other:?}"),
    }
}

#[test]
fn a_request_carries_params_and_out_dir() {
    let line = b"{\"jsonrpc\":\"2.0\",\"id\":2,\"method\":\"job.package\",\"params\":{\"a\":1},\"out_dir\":\"/x\"}";
    let Incoming::Request(r) = parse_line(line) else {
        panic!("request")
    };
    assert_eq!(
        (r.method.as_str(), r.out_dir.as_deref()),
        ("job.package", Some("/x"))
    );
    assert_eq!(r.params.expect("params").text(), "{\"a\":1}");
}

#[test]
fn codes_and_exit_codes() {
    assert_eq!(
        [-32700, -32600, -32601, -32602, -32603, -32800].map(exit_for_error),
        [2, 2, 2, 2, 3, 4]
    );
    assert_eq!(
        (
            gcodile_protocol::EXIT_OK,
            gcodile_protocol::EXIT_REFUSED,
            gcodile_protocol::EXIT_BAD_REQUEST
        ),
        (0, 1, 2)
    );
}

fn registry() -> Registry {
    let mut r = Registry::new();
    r.register("t.ok", |_, _| Ok("{\"ok\":true}".to_owned()))
        .expect("new");
    r.register("t.refused", |_, _| {
        Ok("{\"ok\":false,\"findings\":[]}".to_owned())
    })
    .expect("new");
    r.register("t.bad", |_, _| {
        Err(gcodile_protocol::BadRequest::new("nope").into())
    })
    .expect("new");
    r.register("t.panic", |_, _| panic!("boom")).expect("new");
    r.register("t.fault", |_, _| {
        Err(MethodError::Fault("broken".to_owned()))
    })
    .expect("new");
    r.register("t.list", |_, _| Ok("[1]".to_owned()))
        .expect("new");
    r.register("t.nan", |_, _| Ok("{\"x\": NaN}".to_owned()))
        .expect("new");
    r.register("t.cancel", |_, ctx| {
        ctx.cancel.check()?;
        Ok("{\"ok\":true}".to_owned())
    })
    .expect("new");
    r
}

#[test]
fn dispatch_sorts_answers_into_the_error_model() {
    let r = registry();
    let ctx = Context::silent();
    let code = |m: &str, p: Option<&str>| match r.dispatch(
        m,
        p.map(|t| parse_strict(t).expect("json")).as_ref(),
        &ctx,
    ) {
        Outcome::Error(e) => e.code,
        Outcome::Result { refused, .. } => i64::from(refused) - 1000,
    };
    assert_eq!(code("t.ok", None), -1000);
    assert_eq!(code("t.refused", Some("{}")), -999);
    assert_eq!(code("t.bad", None), -32602);
    assert_eq!(code("t.nope", None), -32601);
    assert_eq!(code("t.ok", Some("[1]")), -32602);
    assert_eq!(code("t.panic", None), -32603);
    assert_eq!(code("t.fault", None), -32603);
    assert_eq!(code("t.list", None), -32603);
    assert_eq!(code("t.nan", None), -32603);
    // null params are {}
    assert_eq!(code("t.ok", Some("null")), -1000);
}

#[test]
fn messages_name_what_python_names() {
    let r = registry();
    let ctx = Context::silent();
    let Outcome::Error(e) = r.dispatch("t.nope", None, &ctx) else {
        panic!("error")
    };
    assert!(
        e.message
            .starts_with("unknown method 't.nope' (this engine has: t.bad, t.cancel, t.fault"),
        "{}",
        e.message
    );
    let p = parse_strict("[1]").expect("json");
    let Outcome::Error(e) = r.dispatch("t.ok", Some(&p), &ctx) else {
        panic!("error")
    };
    assert_eq!(e.message, "t.ok: params must be a JSON object, not list");
    assert_eq!(e.data.as_deref(), Some("{\"findings\":[]}"));
    let Outcome::Error(e) = r.dispatch("t.panic", None, &ctx) else {
        panic!("error")
    };
    assert!(
        e.message
            .contains("engine fault in t.panic (panic: boom); this is a gcodile bug"),
        "{}",
        e.message
    );
    assert!(e.data.expect("data").contains("trace_id"));
}

#[test]
fn a_cancelled_request_answers_32800() {
    let r = registry();
    let flag = CancelFlag::new();
    let mut ctx = Context::silent();
    ctx.cancel = flag.clone();
    assert!(matches!(
        r.dispatch("t.cancel", None, &ctx),
        Outcome::Result { .. }
    ));
    flag.cancel();
    let Outcome::Error(e) = r.dispatch("t.cancel", None, &ctx) else {
        panic!("error")
    };
    assert_eq!((e.code, e.message.as_str()), (-32800, "cancelled"));
}

#[test]
fn a_method_is_registered_once() {
    let mut r = Registry::new();
    r.register("a.b", |_, _| Ok("{}".to_owned()))
        .expect("first");
    assert!(r.register("a.b", |_, _| Ok("{}".to_owned())).is_err());
}

#[test]
fn lines_are_compact_and_ascii() {
    let id = parse_id("5");
    assert_eq!(
        encode_result(&id, "{\"ok\":true}"),
        "{\"jsonrpc\":\"2.0\",\"id\":5,\"result\":{\"ok\":true}}"
    );
    let e = ErrorObject::new(-32800, "cancelled");
    assert_eq!(
        encode_error(&id, &e),
        "{\"jsonrpc\":\"2.0\",\"id\":5,\"error\":{\"code\":-32800,\"message\":\"cancelled\"}}"
    );
    let note = ProgressNote {
        step: "Reading",
        cutter: None,
        seconds: 0.5,
        fraction: Some(2.0),
    };
    assert_eq!(
        encode_progress(&id, &note),
        "{\"jsonrpc\":\"2.0\",\"method\":\"$/progress\",\"params\":{\"token\":5,\"step\":\"Reading\",\"cutter\":null,\"seconds\":0.5,\"fraction\":1.0}}"
    );
    assert_eq!(
        note.line(),
        "{\"step\": \"Reading\", \"cutter\": null, \"seconds\": 0.5, \"fraction\": 1.0}"
    );
    assert_eq!(
        gcodile_protocol::ascii_json("{\"a\":\"m\u{b2} \u{1f600}\"}"),
        "{\"a\":\"m\\u00b2 \\ud83d\\ude00\"}"
    );
}

#[test]
fn the_digest_is_python_s() {
    // json.dumps({"b": 1, "a": [1.5, "x"]}, sort_keys=True, separators=(",", ":")) hashed
    let p = parse_strict("{\"b\": 1, \"a\": [1.5, \"x\"]}").expect("json");
    assert_eq!(p.text(), "{\"a\":[1.5,\"x\"],\"b\":1}");
    assert_eq!(
        input_digest(&p),
        "sha256:27edd5497e48a293750749399a10333aae187927cecaf38c5ac50f54bbaa13b7"
    );
    assert_eq!(input_digest(&p).len(), "sha256:".len() + 64);
}
