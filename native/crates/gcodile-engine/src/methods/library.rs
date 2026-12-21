//! The library family: `library.list` and `library.get` (`gcodile/engine/library.py`), pure reads of the data folder.
//!
//! The shipped values only: the Python engine lays the local settings over them, this one does not.

use gcodile_model::{ProvenanceFlag, ProvenanceMap};
use gcodile_protocol::{BadRequest, Context, MethodError, Params};
use serde_json::{Map, Value, json};

use crate::data::{Data, DataError};

const KINDS: [(&str, &str); 4] = [
    ("machines", "machine"),
    ("cutters", "cutter"),
    ("materials", "material"),
    ("dialects", "dialect"),
];

fn bad(text: impl Into<String>) -> MethodError {
    BadRequest::new(text).into()
}

fn to_json(v: &toml::Value) -> Value {
    match v {
        toml::Value::String(s) => json!(s),
        toml::Value::Integer(i) => json!(i),
        toml::Value::Float(f) => json!(f),
        toml::Value::Boolean(b) => json!(b),
        toml::Value::Datetime(d) => json!(d.to_string()),
        toml::Value::Array(a) => Value::Array(a.iter().map(to_json).collect()),
        toml::Value::Table(t) => {
            Value::Object(t.iter().map(|(k, v)| (k.clone(), to_json(v))).collect())
        }
    }
}

fn table(text: &str, whence: &str) -> Result<toml::Table, MethodError> {
    text.parse::<toml::Table>()
        .map_err(|e| bad(format!("{whence}: {e}")))
}

/// The provenance under `prefix`, field names relative to the entry.
fn prov(p: &ProvenanceMap, prefix: &str) -> Map<String, Value> {
    p.iter()
        .filter(|(k, _)| k.starts_with(prefix))
        .map(|(k, v)| {
            let mut e = Map::new();
            e.insert("note".to_owned(), json!(v.note));
            if let Some(f) = v.flag {
                e.insert("flag".to_owned(), json!(flag_name(f)));
            }
            (k[prefix.len()..].to_owned(), Value::Object(e))
        })
        .collect()
}

fn flag_name(f: ProvenanceFlag) -> &'static str {
    match f {
        ProvenanceFlag::Verify => "VERIFY",
        ProvenanceFlag::Estimate => "ESTIMATE",
    }
}

fn flags(p: &Map<String, Value>) -> Value {
    let n = |f: &str| {
        p.values()
            .filter(|v| v.get("flag").and_then(Value::as_str) == Some(f))
            .count()
    };
    json!({"VERIFY": n("VERIFY"), "ESTIMATE": n("ESTIMATE")})
}

fn fail(e: DataError) -> MethodError {
    bad(e.to_string())
}

struct Entry {
    kind: &'static str,
    id: String,
    title: String,
    library: Option<String>,
    owned: Option<bool>,
    data: Value,
    provenance: Map<String, Value>,
    summary: Value,
}

fn machine(d: &Data, id: &str) -> Result<Entry, MethodError> {
    let (_, p) = d.machine(id).map_err(fail)?;
    let raw = table(&d.machine_text(id).map_err(fail)?, &format!("{id}.toml"))?;
    let mut data = to_json(&toml::Value::Table(raw));
    let obj = data.as_object_mut().expect("a table");
    obj.remove("schema");
    obj.remove("provenance");
    let provenance = prov(&p, "");
    let title = data
        .get("title")
        .and_then(Value::as_str)
        .unwrap_or(id)
        .to_owned();
    let mill = data.get("mill").cloned().unwrap_or(Value::Null);
    let summary = json!({"id": id, "title": title, "kind": data.get("kind"),
        "controller": data.get("controller").cloned().unwrap_or(json!("")),
        "work_area": data.get("work_area").cloned().unwrap_or(json!([])),
        "cutters": mill.get("tools"), "dialect": mill.get("dialect"), "flags": flags(&provenance)});
    Ok(Entry {
        kind: "machine",
        id: id.to_owned(),
        title,
        library: None,
        owned: None,
        data,
        provenance,
        summary,
    })
}

fn cutter(d: &Data, id: &str, library: &str) -> Result<Entry, MethodError> {
    let (tools, p, _) = d.tools(library).map_err(fail)?;
    if !tools.contains_key(id) {
        let ids: Vec<&str> = tools.keys().map(String::as_str).collect();
        return Err(bad(format!(
            "library.get: no cutter '{id}' in the {library} library (it has: {})",
            ids.join(", ")
        )));
    }
    let raw = table(
        &d.tools_text(library).map_err(fail)?,
        &format!("tools/{library}.toml"),
    )?;
    let data = raw.get(id).map_or(Value::Null, to_json);
    let provenance = prov(&p, &format!("{id}."));
    let owned = data.get("owned").and_then(Value::as_bool).unwrap_or(false);
    let mut summary = json!({"id": id, "library": library, "type": data.get("type"), "diameter": data.get("diameter"),
        "flutes": data.get("flutes"), "owned": owned, "flags": flags(&provenance)});
    if data.get("type").and_then(Value::as_str) == Some("vbit") {
        summary["angle"] = data.get("angle").cloned().unwrap_or(Value::Null);
        summary["tip_flat"] = data.get("tip_flat").cloned().unwrap_or(json!(0.0));
    }
    Ok(Entry {
        kind: "cutter",
        id: id.to_owned(),
        title: id.to_owned(),
        library: Some(library.to_owned()),
        owned: Some(owned),
        data,
        provenance,
        summary,
    })
}

fn material(d: &Data, id: &str) -> Result<Entry, MethodError> {
    let (mats, p, _) = d.materials().map_err(fail)?;
    if !mats.contains_key(id) {
        let ids: Vec<&str> = mats.keys().map(String::as_str).collect();
        return Err(bad(format!(
            "library.get: no material '{id}' (known: {})",
            ids.join(", ")
        )));
    }
    let raw = table(
        &d.tools_text("materials").map_err(fail)?,
        "tools/materials.toml",
    )?;
    let data = raw.get(id).map_or(Value::Null, to_json);
    let provenance = prov(&p, &format!("{id}."));
    let title = data
        .get("title")
        .and_then(Value::as_str)
        .unwrap_or(id)
        .to_owned();
    let summary = json!({"id": id, "title": title, "preset": data.get("preset"),
        "thicknesses": data.get("thicknesses").cloned().unwrap_or(json!([])),
        "sheet": data.get("sheet").cloned().unwrap_or(json!([])), "flags": flags(&provenance)});
    Ok(Entry {
        kind: "material",
        id: id.to_owned(),
        title,
        library: None,
        owned: None,
        data,
        provenance,
        summary,
    })
}

fn dialect(d: &Data, id: &str) -> Result<Entry, MethodError> {
    let dia = d.dialect(id).map_err(fail)?;
    let raw = table(
        &d.dialect_text(id).map_err(fail)?,
        &format!("dialects/{id}.toml"),
    )?;
    let mut data = to_json(&toml::Value::Table(raw));
    let obj = data.as_object_mut().expect("a table");
    obj.remove("schema");
    obj.remove("provenance");
    let provenance = prov(&dia.provenance, "");
    let summary = json!({"id": id, "title": dia.title, "flags": flags(&provenance)});
    Ok(Entry {
        kind: "dialect",
        id: id.to_owned(),
        title: dia.title.clone(),
        library: None,
        owned: None,
        data,
        provenance,
        summary,
    })
}

/// Cutters of every library, in the file's order.
fn all_cutters(d: &Data) -> Result<Vec<Entry>, MethodError> {
    let mut out = Vec::new();
    for lib in d.cutter_libraries() {
        let (_, _, order) = d.tools(&lib).map_err(fail)?;
        for id in order {
            out.push(cutter(d, &id, &lib)?);
        }
    }
    Ok(out)
}

/// `library.list {"kinds"?: [...]}`.
///
/// # Errors
/// A bad request for a `kinds` that is not a list of the four kinds.
pub fn list(params: &Params, _ctx: &Context, d: &Data) -> Result<String, MethodError> {
    let p: Value = serde_json::from_str(&params.text()).map_err(|e| bad(e.to_string()))?;
    let names: Vec<&str> = KINDS.iter().map(|k| k.0).collect();
    let wanted: Vec<String> = match p.get("kinds") {
        None => names.iter().map(|s| (*s).to_owned()).collect(),
        Some(Value::Array(a))
            if !a.is_empty()
                && a.iter()
                    .all(|k| k.as_str().is_some_and(|s| names.contains(&s))) =>
        {
            a.iter()
                .filter_map(|k| k.as_str().map(str::to_owned))
                .collect()
        }
        Some(_) => {
            return Err(bad(format!(
                "library.list: kinds must be a list of {}",
                names.join(", ")
            )));
        }
    };
    let mut out = Map::new();
    out.insert("ok".to_owned(), json!(true));
    for name in names {
        if !wanted.iter().any(|w| w == name) {
            continue;
        }
        let entries: Vec<Entry> = match name {
            "machines" => d
                .machine_ids()
                .iter()
                .map(|m| machine(d, m))
                .collect::<Result<_, _>>()?,
            "cutters" => all_cutters(d)?,
            "materials" => {
                let (_, _, order) = d.materials().map_err(fail)?;
                order
                    .iter()
                    .map(|m| material(d, m))
                    .collect::<Result<_, _>>()?
            }
            _ => d
                .dialect_ids()
                .iter()
                .map(|m| dialect(d, m))
                .collect::<Result<_, _>>()?,
        };
        out.insert(
            name.to_owned(),
            Value::Array(entries.into_iter().map(|e| e.summary).collect()),
        );
    }
    Ok(Value::Object(out).to_string())
}

/// `library.get {"kind", "id", "library"?}`.
///
/// # Errors
/// A bad request for a kind or id that is not one.
pub fn get(params: &Params, _ctx: &Context, d: &Data) -> Result<String, MethodError> {
    let p: Value = serde_json::from_str(&params.text()).map_err(|e| bad(e.to_string()))?;
    let kind = p
        .get("kind")
        .and_then(Value::as_str)
        .filter(|k| KINDS.iter().any(|x| x.1 == *k));
    let Some(kind) = kind else {
        let shown = p.get("kind").map_or("None".to_owned(), |v| match v {
            Value::String(s) => format!("'{s}'"),
            other => other.to_string(),
        });
        let names: Vec<&str> = KINDS.iter().map(|k| k.1).collect();
        return Err(bad(format!(
            "library.get: kind must be one of {}, not {shown}",
            names.join(", ")
        )));
    };
    let Some(id) = p
        .get("id")
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
    else {
        return Err(bad("library.get: id must be given as text"));
    };
    let library = match p.get("library") {
        None | Some(Value::Null) => None,
        Some(Value::String(s)) => Some(s.as_str()),
        Some(_) => return Err(bad("library.get: library must be text, e.g. \"mill\"")),
    };
    let entry = match kind {
        "machine" => {
            if !d.machine_ids().iter().any(|m| m == id) {
                return Err(bad(format!(
                    "library.get: no machine '{id}' (known: {})",
                    d.machine_ids().join(", ")
                )));
            }
            machine(d, id)?
        }
        "cutter" => {
            let libs = d.cutter_libraries();
            if let Some(l) = library {
                if !libs.iter().any(|x| x == l) {
                    return Err(bad(format!(
                        "library.get: no cutter library '{l}' (known: {})",
                        libs.join(", ")
                    )));
                }
                cutter(d, id, l)?
            } else {
                let mut found = None;
                for l in &libs {
                    if d.tools(l).map_err(fail)?.0.contains_key(id) {
                        found = Some(cutter(d, id, l)?);
                        break;
                    }
                }
                found.ok_or_else(|| {
                    bad(format!(
                        "library.get: no cutter '{id}' in the libraries {}",
                        libs.join(", ")
                    ))
                })?
            }
        }
        "material" => material(d, id)?,
        _ => {
            if !d.dialect_ids().iter().any(|x| x == id) {
                return Err(bad(format!(
                    "library.get: no dialect '{id}' (known: {})",
                    d.dialect_ids().join(", ")
                )));
            }
            dialect(d, id)?
        }
    };
    let mut out = Map::new();
    out.insert("ok".to_owned(), json!(true));
    out.insert("kind".to_owned(), json!(entry.kind));
    out.insert("id".to_owned(), json!(entry.id));
    out.insert("title".to_owned(), json!(entry.title));
    if let Some(l) = entry.library {
        out.insert("library".to_owned(), json!(l));
    }
    if let Some(o) = entry.owned {
        out.insert("owned".to_owned(), json!(o));
    }
    out.insert("data".to_owned(), entry.data);
    out.insert("provenance".to_owned(), Value::Object(entry.provenance));
    Ok(Value::Object(out).to_string())
}
