//! The draft preview payloads of `gcodile-model` (`VerifiedFileSummary`, `ToolpathPreview`) for a planned job.
//!
//! The Python engine has no producer of these yet (their wire shape freezes with protocol v3): they are filled
//! from the same data the setup sheet and the files use, with no rule of their own.

use gcodile_model::{Toolpath, ToolpathPreview, VerifiedFileSummary};

use crate::files::FilePlan;
use crate::setup::SetupFile;

/// One summary per file, in file order: its name, cutter, spindle speed, run time and findings.
#[must_use]
pub fn file_summaries(files: &[SetupFile]) -> Vec<VerifiedFileSummary> {
    files
        .iter()
        .map(|f| VerifiedFileSummary {
            name: f.nc.clone(),
            tool_id: f.tool.id.clone(),
            rpm: f.rpm,
            minutes: f.minutes,
            findings: f.findings.clone(),
        })
        .collect()
}

/// One preview per file, in file order: the moves of its toolpaths in cutting order, one after the other.
///
/// # Panics
/// When a [`FilePlan`] names a toolpath index that `toolpaths` does not have (plans from [`crate::plan_files`] over
/// the same toolpaths never do).
#[must_use]
pub fn toolpath_previews(toolpaths: &[Toolpath], files: &[FilePlan]) -> Vec<ToolpathPreview> {
    files
        .iter()
        .map(|f| ToolpathPreview {
            tool_id: f.tool_id.clone(),
            moves: f
                .toolpaths
                .iter()
                .flat_map(|&i| toolpaths[i].moves.iter().copied())
                .collect(),
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use gcodile_model::Move;

    use super::*;
    use crate::plan_files;

    #[test]
    fn previews_follow_the_files() {
        let mv = |x: f64| Move {
            x,
            y: 0.0,
            z: 0.0,
            feed: None,
        };
        let tp = |tool: &str, xs: &[f64]| Toolpath {
            tool_id: tool.to_owned(),
            rpm: 1,
            moves: xs.iter().map(|&x| mv(x)).collect(),
            label: String::new(),
            findings: Vec::new(),
        };
        let tps = [tp("a", &[1.0]), tp("b", &[2.0]), tp("a", &[3.0, 4.0])];
        let files = plan_files("j", &tps, &[]);
        let previews = toolpath_previews(&tps, &files);
        assert_eq!(previews.len(), 2);
        assert_eq!(previews[0].tool_id, "a");
        let xs: Vec<f64> = previews[0].moves.iter().map(|m| m.x).collect();
        assert_eq!(xs, vec![1.0, 3.0, 4.0]);
        assert_eq!(previews[1].moves.len(), 1);
    }
}
