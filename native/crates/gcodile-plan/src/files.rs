//! One `.nc` file per tool (`gcodile/job.py`'s `build_job`): which toolpaths go into which file, in what order, and
//! what the file is called.

use gcodile_model::Toolpath;
use serde::{Deserialize, Serialize};

/// One G-code file of a job: one tool, its toolpaths in cutting order.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct FilePlan {
    /// The cutter's id.
    pub tool_id: String,
    /// The file name without extension: the job name, plus `_<n>_<tool>` when the job has more than one file.
    pub stem: String,
    /// Indices into the job's toolpaths, in cutting order.
    pub toolpaths: Vec<usize>,
    /// The spindle speed of the file: its first toolpath's.
    pub rpm: u32,
}

impl FilePlan {
    /// The G-code file's name (`<stem>.nc`).
    #[must_use]
    pub fn nc(&self) -> String {
        format!("{}.nc", self.stem)
    }

    /// The simulation preview's name (`<stem>.png`).
    #[must_use]
    pub fn preview(&self) -> String {
        format!("{}.png", self.stem)
    }
}

/// The files of a job whose operations gave `toolpaths` (in operation order), as `build_job` groups them: the cutters
/// of `tool_order` first, in that order, then the others in the order the toolpaths first use them. A listed cutter
/// with nothing to cut has no file. With more than one file, file `n` (from 1) is called `<job>_<n>_<tool>`, else
/// `<job>`. It does not refuse a machine that is not a mill: in this slice only [`crate::setup_sheet`] does.
#[must_use]
pub fn plan_files(job_name: &str, toolpaths: &[Toolpath], tool_order: &[String]) -> Vec<FilePlan> {
    // Python: a dict seeded with tool_order's keys (a repeated key keeps its first place), then setdefault per toolpath
    let mut groups: Vec<(&str, Vec<usize>)> = Vec::new();
    for tool in tool_order {
        slot(&mut groups, tool);
    }
    for (i, tp) in toolpaths.iter().enumerate() {
        let at = slot(&mut groups, &tp.tool_id);
        groups[at].1.push(i);
    }
    groups.retain(|(_, tps)| !tps.is_empty());
    let several = groups.len() > 1;
    groups
        .into_iter()
        .enumerate()
        .map(|(n, (tool, tps))| FilePlan {
            tool_id: tool.to_owned(),
            stem: if several {
                format!("{job_name}_{}_{tool}", n + 1)
            } else {
                job_name.to_owned()
            },
            rpm: toolpaths[tps[0]].rpm,
            toolpaths: tps,
        })
        .collect()
}

/// The index of `tool`'s group, appended when new (a Python dict's insertion order).
fn slot<'a>(groups: &mut Vec<(&'a str, Vec<usize>)>, tool: &'a str) -> usize {
    groups
        .iter()
        .position(|(t, _)| *t == tool)
        .unwrap_or_else(|| {
            groups.push((tool, Vec::new()));
            groups.len() - 1
        })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tp(tool: &str, rpm: u32) -> Toolpath {
        Toolpath {
            tool_id: tool.to_owned(),
            rpm,
            moves: Vec::new(),
            label: String::new(),
            findings: Vec::new(),
        }
    }

    #[test]
    fn one_tool_keeps_the_job_name() {
        let files = plan_files("heart", &[tp("a", 1), tp("a", 2)], &[]);
        assert_eq!(files.len(), 1);
        assert_eq!(files[0].nc(), "heart.nc");
        assert_eq!(files[0].preview(), "heart.png");
        assert_eq!(files[0].toolpaths, vec![0, 1]);
        assert_eq!(files[0].rpm, 1);
    }

    #[test]
    fn tool_order_first_then_first_use() {
        let tps = [tp("b", 1), tp("a", 2), tp("c", 3), tp("b", 4)];
        let order = ["c".to_owned(), "x".to_owned(), "c".to_owned()];
        let files = plan_files("j", &tps, &order);
        let got: Vec<_> = files
            .iter()
            .map(|f| (f.stem.as_str(), f.toolpaths.clone()))
            .collect();
        assert_eq!(
            got,
            vec![
                ("j_1_c", vec![2]),
                ("j_2_b", vec![0, 3]),
                ("j_3_a", vec![1])
            ]
        );
    }

    #[test]
    fn no_toolpaths_no_files() {
        assert!(plan_files("j", &[], &["a".to_owned()]).is_empty());
    }
}
