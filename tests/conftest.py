"""Every test sees the machine profiles and tool libraries as shipped: no local settings from private/settings/.

The default run leaves out the tests marked `slow` (SLOW below) and the bench; `pytest -m "not bench"` runs all tests."""
import os

import pytest

# Tests of 4 s and more in a full run on this 8-core machine while other jobs ran (`pytest --durations=0`, load
# about 10, 2026-11-30), marked `slow`. A name without [...] marks every case of the test. A name that no longer
# exists is an error.
SLOW = {
    "test_app.py": ["test_api_runs_the_workflow_and_shares_the_project_with_an_agent", "test_cli_drives_the_same_workflow"],
    "test_cancel.py": [  # a build per progress step / per sampled check; the bench V-carve cancelled three times
        "test_cancel_from_progress_stops_before_the_next_step[vcarve]",
        "test_long_loops_check_the_token_and_not_too_often[vcarve]",
        "test_cancelled_bench_vcarve_stops_within_a_bounded_time",
    ],
    "test_code.py": ["test_api_opens_code_projects"],
    # plans the V-inlay pair of the L, as test_inlay_paths.py::test_files_pass_the_strict_check (slow there too)
    "test_dialect.py": ["test_the_inlay_pair_is_written_without_arcs"],
    "test_engine_pair.py": ["test_package_makes_the_golden_pair"],   # builds the notch pair, as test_golden_notch_inlay_nc
    "test_goldens.py": [
        "test_golden_milling_case[sign-vengrave]",
        "test_golden_milling_case[b2-vcarve-plain]",
        "test_golden_milling_case[b2-vcarve-clear]",
        "test_golden_milling_case[star-clear]",
        "test_golden_notch_inlay_nc",
    ],
    "test_inkscape_inlay.py": [
        "test_groups_fill_rules_holes_islands_and_metadata_are_resolved",
        "test_around_the_plug_and_facing[clear_board-False-True]",
        "test_outline_lies_above_the_drawing_in_its_group_and_is_replaced_not_duplicated",
        "test_outline_read_back_in_mm_is_the_commands_outline",
        "test_outline_and_its_drawing_never_go_into_one_pair_silently",
        "test_outline_of_a_drawing_without_id_is_replaced_by_position",
    ],
    "test_inlay_acceptance.py": [  # the public fixture through the command, once per owned bit: 1-2.5 min each
        "test_command_makes_four_files_and_the_pictures", "test_depths", "test_flat_cutter_works_down_from_the_true_top",
        "test_plate_is_cut_out_with_tabs", "test_thin_line_and_island_are_kept", "test_plug_is_mirrored_on_its_board",
        "test_fit", "test_time", "test_setup_sheet", "test_plug_board_options_on_the_fixture",
        "test_squares_of_constant_height_give_the_plain_grid_numbers_on_the_fixture",
        "test_shifted_plug_is_refused_on_the_fixture", "test_v_bit_alone_takes_too_long_for_the_fixture",
    ],
    "test_inlay_fit.py": [
        "test_pair_passes_with_margins", "test_wording",
        "test_squares_of_constant_height_give_the_numbers_of_the_plain_grid",
        "test_cell_over_the_limit_is_split_and_judged_on_its_parts", "test_no_flat_floor",
        "test_corner_without_relief_fails", "test_missing_work_fails", "test_plug_not_mirrored_or_shifted_fails",
        "test_feature_missing_from_one_board_fails", "test_cuts_that_are_no_part_of_a_pair_fail", "test_limits",
    ],
    "test_inlay_outline.py": [
        "test_outline_is_the_pairs_common_section_and_reads_back_unchanged",
        "test_sharp_point_alone_is_rounded_to_what_the_tip_cuts", "test_command_line",
    ],
    "test_inlay_package.py": [
        "test_one_command_makes_the_checked_pair", "test_file_that_fails_its_own_check_stops_the_pair",
        "test_rejected_half_leaves_no_file_of_the_pair", "test_long_job_needs_a_yes_and_the_yes_skips_no_check",
        "test_v_only_pair", "test_faced_board_cleared_all_over", "test_faced_board_with_a_cut_out",
    ],
    "test_inlay_paths.py": [
        "test_sections_of_a_flat_tip_are_exact", "test_files_pass_the_strict_check",
        "test_pair_fits[30.0-0.5]", "test_pair_fits[60.0-0.3]", "test_pair_fits[30.0-0.2]",
        "test_without_corner_passes_the_plug_does_not_go_in[30.0]",
        "test_without_floor_clearing_or_mirror_the_plug_does_not_go_in", "test_islands_and_separate_shapes",
        "test_line_too_thin_for_the_tip_is_cleared_from_the_plug", "test_facing_is_the_first_block_of_the_plug_s_flat_file",
        "test_clearing_the_whole_board_outside_the_drawing", "test_clearing_the_whole_board_needs_only_1_mm_beside_the_plug",
        "test_v_only_and_a_smaller_flat_cutter", "test_floor_too_narrow_for_the_flat_cutter_is_left_to_the_v_bit",
    ],
    # the job family of protocol v3: each builds a job two or three times (legacy, v2 and v3, or plan and package)
    "test_engine_job.py": [
        "test_v2_job_and_its_v3_translation_make_the_files_package_makes",
        "test_plan_writes_no_file_and_names_what_package_would_write",
        "test_refusal_after_the_build_leaves_the_result_and_the_failure_previews",
        "test_arcs_go_in_and_a_cutter_per_operation_gives_one_file_each_cut_free_last",
    ],
    # protocol v3 goldens: each case that builds (job.plan, job.package) through engine call, all of them in a session
    "test_golden_v3.py": [
        "test_golden_v3_through_one_serve_session[builds]",
        *(f"test_golden_v3_through_engine_call[{n}]" for n in (
            "job-sign-v1-package", "job-sign-v3-plan", "job-sign-v3-package", "job-curves-v3-package",
            "job-carved-v3-plan", "job-refused-v3-package")),
    ],
    "test_layers.py": [
        "test_stack_builds_every_layer", "test_previews_take_a_position_per_moving_layer",
        "test_laser_layer_is_cut_and_engraved_on_the_laser", "test_stack_air_frame_reaches_every_mill_file",
    ],
    "test_package.py": [
        "test_hangboard_three_depths_and_an_engraved_line", "test_extension_hangboard_and_heart_fixtures",
        "test_make_menu_end_to_end", "test_result_window_does_not_block_the_extension",
        "test_packaged_file_keeps_line_limit_and_stays_above_zero",
        "test_make_v_carve_end_to_end_with_progress_and_cancel",
    ],
    "test_native.py": [
        "test_installed_native_simplify_matches_python_on_b2_goldens",  # both b2 toolpaths, 3 tolerances
        "test_native_parse_matches_python_on_the_large_goldens",  # inlay, V-carves & star: up to 190 000 lines/file
        "test_native_verify_kernels_match_python_on_b2_vcarve",  # the numpy heightmap and sweep of a whole V-carve
        "test_native_post_matches_the_large_goldens",  # the same files written by the kernel `post`
        "test_native_post_arcs_keep_the_path_and_the_verdict[b2-vcarve-plain]",  # read finely and checked twice
        # ADR 0016 gate A: two builds of each V-carve, swept and checked twice, 30-100 s per case
        "test_native_medial_paths_pass_the_adr_0016_gates",
    ],
    "test_parallel.py": ["test_side_by_side_is_the_same_as_one_after_the_other"],
    "test_pieces.py": ["test_stack_mills_and_shows_its_pieces"],
    "test_pipeline.py": ["test_every_written_line_is_short"],
    "test_plan.py": [
        "test_plan_counts_sheets_tool_changes_and_what_is_missing",
        "test_project_build_writes_plan_and_a_self_contained_viewer",
        "test_a_layered_project_is_nested_with_or_without_sheet",
    ],
    "test_plate.py": [
        "test_laser_handoff_mill_first_marks_line_up", "test_layered_plate_turns_a_wheel", "test_cli_plate_layers",
    ],
    "test_verify_parity.py": [  # both checkers on the large goldens, 300 random programs, a V-carve built twice
        "test_native_check_matches_python_on_the_large_goldens",
        "test_native_check_matches_python_on_many_random_programs",
        "test_either_build_judged_by_either_checker[b2-vcarve-plain]",
    ],
    "test_vbit_sim.py": ["test_carving_matches_the_stamp_by_stamp_loop", "test_grid_scan_equals_every_move_at_every_point"],
    "test_vcarve.py": [
        "test_the_public_shape_is_carved_to_its_sections", "test_a_lowered_reference_widens_the_top",
        "test_a_noisy_outline_is_carved_to_its_sections", "test_a_noisy_outline_carves_fewer_lines",
        "test_acute_and_concave_corners_and_separate_letters",
    ],
    "test_vcarve_clearing.py": [
        "test_the_floor_is_cleared_within_the_ridge_limit",
        "test_walls_are_unchanged_and_nothing_is_cut_outside_the_drawing",
        "test_rows_further_apart_leave_uncut_floor_that_is_reported",
        "test_files_are_built_in_cutting_order_with_a_tool_change_each",
        "test_reached_merges_the_moves_without_moving_the_edge[v-60deg-pointed]",
    ],
    "test_vengrave.py": ["test_the_sign_is_carved_through_the_simulation"],
    "test_workflow.py": [
        "test_build_makes_checked_files_and_the_two_level_sheet", "test_air_frame_setting_reaches_the_mill_files",
        "test_layer_redraw_round_trip_build_and_revert", "test_image_rpm_and_all_speeds_reach_layer_and_sheet_files",
    ],
}


@pytest.fixture(autouse=True, scope="session")
def _no_local_settings(tmp_path_factory):
    os.environ["GCODILE_SETTINGS"] = str(tmp_path_factory.mktemp("settings"))
    yield


@pytest.hookimpl(tryfirst=True)  # before -m deselects
def pytest_collection_modifyitems(config, items):
    seen: dict[str, set[str]] = {}
    for item in items:
        file = item.path.name
        names = {item.name, item.originalname}
        seen.setdefault(file, set()).update(names)
        if names & set(SLOW.get(file, ())):
            item.add_marker(pytest.mark.slow)
    if any("::" in arg for arg in config.args):
        return  # single tests asked for: the rest of their files was not collected
    stale = [f"{file}::{name}" for file, names in SLOW.items() if file in seen for name in names if name not in seen[file]]
    if stale:
        raise pytest.UsageError(f"tests/conftest.py SLOW names tests that do not exist: {stale}")
