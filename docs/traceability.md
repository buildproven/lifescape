# Requirements traceability matrix

V-model trace from each approved requirement in `docs/prd/lifescape-place-discovery.md` down to its
architecture and design, its code, and the tests that verify it. `tests/test_traceability.py`
fails when a requirement is missing, its quoted text no longer matches the PRD, or any reference
does not resolve to a real file and symbol. Update this table in the same change as any
requirement, design, code, or test change (PRD section 11).

```text
requirements (PRD) ─▶ architecture/design (ADR, docs) ─▶ code ─▶ unit/integration tests
        ▲                                                              │
        └───────── system and acceptance tests (browser journeys) ◀────┘
```

| ID | Requirement (PRD text) | Architecture and design | Code | Unit and integration tests | System and acceptance tests |
|---|---|---|---|---|---|
| G1 | A first-time user can go from no | `docs/decisions/ADR-place-discovery-contract.md::Decision` | `src/lifescape/discovery.py::DiscoveryService` `src/lifescape/web.py::recommend_places` | `tests/test_discovery.py::test_real_search_is_deterministic_serving_only_and_fast` | `tests/test_user_journey.py::test_discovery_journey_from_example_town_to_recovered_shortlist` |
| G2 | A user can refine the recommendations and | `docs/design/discovery-journey.md::Shortlist` | `src/lifescape/static/app.js::setDecision` `src/lifescape/static/scenario.js::load` | `tests/test_web.py::test_discovery_recommendations_return_the_documented_body_without_running_evidence` | `tests/test_user_journey.py::test_discovery_journey_from_example_town_to_recovered_shortlist` |
| G3 | Every recommendation shows the criteria that caused | `docs/decisions/ADR-place-discovery-contract.md::Why this seam is deep` | `src/lifescape/discovery.py::_explain` `src/lifescape/static/app.js::whyPanel` | `tests/test_discovery.py::test_every_recommendation_has_two_reasons_a_difference_and_traceable_prose` `tests/test_discovery.py::test_field_details_label_every_value_as_discovery_data_or_missing` | `tests/test_user_journey.py::test_discovery_journey_from_example_town_to_recovered_shortlist` |
| G4 | A user can promote two or more | `docs/design/discovery-journey.md::Evidence handoff` | `src/lifescape/static/app.js::runnablePlaceIds` `src/lifescape/static/app.js::renderHandoff` | `tests/test_web.py::test_imported_evidence_requires_two_selected_towns` | `tests/test_user_journey.py::test_evidence_handoff_runs_only_with_reviewed_evidence` |
| G5 | Tier C, synthetic, missing, or otherwise unverified | `docs/architecture.md::discovery layer` | `src/lifescape/discovery.py::SearchProfile` `src/lifescape/evidence.py::validate_source` | `tests/test_source_policy.py::test_tier_c_is_never_decision_evidence` `tests/test_discovery.py::test_a_discovery_record_cannot_become_an_observation` `tests/test_discovery.py::test_discovery_module_imports_no_evidence_gate_or_scoring_seam` | `tests/test_user_journey.py::test_evidence_handoff_runs_only_with_reviewed_evidence` |
| FR1 | The primary local-app action is Find places, | `docs/design/discovery-journey.md::Stages` | `src/lifescape/templates/app.html` `src/lifescape/static/app.js::onNext` | `tests/test_web.py::test_local_app_loads_guided_workspace` | `tests/test_user_journey.py::test_discovery_journey_from_example_town_to_recovered_shortlist` |
| FR2 | A search profile accepts zero to two | `docs/decisions/ADR-place-discovery-contract.md::Decision` | `src/lifescape/discovery.py::SearchProfile` `src/lifescape/static/app.js::buildRequest` | `tests/test_discovery.py::test_two_supported_qualities_alone_can_search` `tests/test_discovery.py::test_invalid_profiles_fail_validation` | `tests/test_user_journey.py::test_discovery_journey_from_example_town_to_recovered_shortlist` |
| FR2a | An explicit user target overrides exemplar targets | `docs/decisions/ADR-place-discovery-contract.md::Invariants` | `src/lifescape/discovery.py::_component` | `tests/test_discovery.py::test_explicit_target_overrides_exemplar_for_that_dimension` `tests/test_discovery.py::test_two_exemplars_use_best_similarity_once_and_record_all_targets` | `tests/test_user_journey.py::test_discovery_journey_from_example_town_to_recovered_shortlist` |
| FR2b | After exemplar lookup and explicit-target validation, the | `docs/decisions/ADR-place-discovery-contract.md::Invariants` | `src/lifescape/discovery.py::resolve_targets` `src/lifescape/static/app.js::updateTargetSummary` | `tests/test_discovery.py::test_profiles_that_cannot_search_are_rejected` `tests/test_web.py::test_discovery_requires_two_supported_targets_or_returns_422` | `tests/test_user_journey.py::test_discovery_blocks_search_until_two_qualities_exist_and_flags_small_towns` |
| FR2c | A candidate's total match is the sum | `docs/decisions/ADR-place-discovery-contract.md::Decision` | `src/lifescape/discovery.py::search` | `tests/test_discovery.py::test_missing_values_never_raise_a_score_and_keep_their_weight` `tests/test_discovery.py::test_priorities_change_the_denominator` | `tests/test_user_journey.py::test_discovery_journey_from_example_town_to_recovered_shortlist` |
| FR3 | Desired qualities and hard constraints are separate | `docs/decisions/ADR-place-discovery-contract.md::Invariants` | `src/lifescape/discovery.py::_check_constraints` | `tests/test_discovery.py::test_known_failing_hard_constraint_excludes_and_unknown_stays_visible` `tests/test_discovery.py::test_state_and_region_filters_are_constraints_not_score_components` | `tests/test_user_journey.py::test_discovery_journey_from_example_town_to_recovered_shortlist` |
| FR4 | The first catalog supports population, housing cost, | `docs/data-dictionary.md::Discovery catalog fields` | `scripts/build_place_catalog.py::coverage_and_bounds` `scripts/build_place_catalog.py::build_rows` | `tests/test_discovery.py::test_shipped_catalog_meets_the_fr4_coverage_floor` `tests/test_discovery.py::test_shipped_manifest_records_provenance_and_unsupported_qualities` `tests/test_catalog_build.py::test_rows_derive_fields_disambiguate_names_and_skip_territories` | `tests/test_packaging.py::test_installed_wheel_runs_benchmark_outside_checkout` |
| FR5 | Discovery uses a versioned catalog of U.S. | `docs/decisions/ADR-place-discovery-contract.md::Decision` | `src/lifescape/discovery.py::PlaceCatalog` `src/lifescape/web.py::lookup_places` | `tests/test_discovery.py::test_small_towns_are_lookup_only_not_exemplars` `tests/test_discovery.py::test_lookup_is_accent_and_case_insensitive_and_ranks_exact_first` `tests/test_web.py::test_discovery_lookup_flags_towns_below_the_serving_population` | `tests/test_user_journey.py::test_discovery_blocks_search_until_two_qualities_exist_and_flags_small_towns` |
| FR6 | For the same catalog version and search | `docs/decisions/ADR-place-discovery-contract.md::Invariants` | `src/lifescape/discovery.py::search` | `tests/test_discovery.py::test_repeat_search_is_byte_identical` | `tests/test_web.py::test_discovery_recommendations_return_the_documented_body_without_running_evidence` |
| FR7 | A successful initial search returns 10 distinct | `docs/decisions/ADR-place-discovery-contract.md::Decision` | `src/lifescape/discovery.py::DEFAULT_RECOMMENDATION_LIMIT` `src/lifescape/discovery.py::search` | `tests/test_discovery.py::test_exemplar_is_never_recommended_and_catalog_partition_holds` `tests/test_discovery.py::test_limit_caps_results_and_ranks_are_sequential` | `tests/test_user_journey.py::test_discovery_journey_from_example_town_to_recovered_shortlist` |
| FR8 | Each recommendation includes its place and state, | `docs/decisions/ADR-place-discovery-contract.md::Decision` | `src/lifescape/discovery.py::search` | `tests/test_discovery.py::test_fixture_search_matches_hand_computed_order_and_totals` `tests/test_discovery.py::test_equal_totals_rank_more_components_first_before_place_id` | `tests/test_user_journey.py::test_discovery_journey_from_example_town_to_recovered_shortlist` |
| FR8a | A candidate requires at least two non-null, | `docs/decisions/ADR-place-discovery-contract.md::Invariants` | `src/lifescape/discovery.py::MINIMUM_MATCH_COMPONENTS` `src/lifescape/discovery.py::_component` | `tests/test_discovery.py::test_candidates_with_fewer_than_two_components_are_counted_not_recommended` `tests/test_discovery.py::test_clipping_is_recorded_and_not_called_an_exact_match` | `tests/test_user_journey.py::test_discovery_journey_from_example_town_to_recovered_shortlist` |
| FR9 | Generated prose can summarize structured match data, | `docs/decisions/ADR-place-discovery-contract.md::As built` | `src/lifescape/discovery.py::_explain` | `tests/test_discovery.py::test_every_recommendation_has_two_reasons_a_difference_and_traceable_prose` | `tests/test_user_journey.py::test_discovery_journey_from_example_town_to_recovered_shortlist` |
| FR10 | The user can mark a recommendation Keep, | `docs/design/discovery-journey.md::State model` | `src/lifescape/static/app.js::setDecision` `src/lifescape/static/app.js::movementText` `src/lifescape/discovery.py::SearchProfile` | `tests/test_discovery.py::test_user_excluded_places_are_removed_and_counted` | `tests/test_user_journey.py::test_discovery_rerun_explains_movement_and_replaces_rejected_towns` |
| FR11 | The user can open a Why this | `docs/design/discovery-journey.md::Why-this-place` | `src/lifescape/static/app.js::whyPanel` | `tests/test_discovery.py::test_clipping_is_recorded_and_not_called_an_exact_match` `tests/test_discovery.py::test_field_details_label_every_value_as_discovery_data_or_missing` | `tests/test_user_journey.py::test_discovery_journey_from_example_town_to_recovered_shortlist` |
| FR12 | The user can save at least three | `docs/design/discovery-journey.md::State model` | `src/lifescape/static/scenario.js::save` `src/lifescape/static/app.js::persist` | `tests/test_user_journey.py::test_discovery_recovers_from_a_malformed_saved_search` `tests/test_user_journey.py::test_discovery_adds_a_small_town_manually_and_exports_json` | `tests/test_user_journey.py::test_discovery_journey_from_example_town_to_recovered_shortlist` |
| FR13 | The user can promote any two or | `docs/design/discovery-journey.md::Evidence handoff` | `src/lifescape/static/app.js::runnablePlaceIds` `src/lifescape/static/app.js::runComparison` | `tests/test_web.py::test_imported_evidence_requires_two_selected_towns` | `tests/test_user_journey.py::test_evidence_handoff_runs_only_with_reviewed_evidence` |
| FR14 | A discovery recommendation cannot itself satisfy an | `docs/architecture.md::discovery layer` | `src/lifescape/discovery.py::DiscoveryService` `src/lifescape/gates.py::evaluate_gates` | `tests/test_discovery.py::test_a_discovery_record_cannot_become_an_observation` `tests/test_missing_data.py::test_missing_critical_metric_is_blocking_unknown` `tests/test_source_policy.py::test_tier_c_is_never_decision_evidence` | `tests/test_user_journey.py::test_evidence_handoff_runs_only_with_reviewed_evidence` |
| FR15 | Reviewed CSV import remains available under an | `docs/design/discovery-journey.md::Evidence handoff` | `src/lifescape/static/app.js::importEvidence` | `tests/test_web.py::test_local_app_inspects_imported_evidence` | `tests/test_user_journey.py::test_advanced_evidence_import_runs_without_discovery` |
| FR16 | The read-only hosted example uses static, clearly | `docs/local-app-spec.md::Product boundary` | `src/lifescape/templates/demo.html` | `tests/test_web.py::test_hosted_example_illustrates_discovery_shortlist_verification_with_no_inputs` | `tests/test_user_journey.py::test_hosted_disclosure_survives_without_javascript` |
| FR17 | The lifescape mcp stdio server exposes every | `docs/architecture.md::MCP agent surface` | `src/lifescape/mcp_server.py::create_server` `src/lifescape/mcp_server.py::serve` | `tests/test_mcp_server.py::test_req_mcp_1_lists_four_tools_with_strict_input_schemas` `tests/test_mcp_server.py::test_req_mcp_1_rejects_arguments_outside_the_schema` | `tests/test_mcp_server.py::test_req_mcp_1_lifescape_mcp_serves_over_stdio` |
| FR18 | The find_place and discover_towns tools run the | `docs/architecture.md::MCP agent surface` | `src/lifescape/mcp_server.py::create_server` `src/lifescape/mcp_server.py::find_place` `src/lifescape/mcp_server.py::discover_towns` | `tests/test_mcp_server.py::test_req_mcp_2_find_place_returns_catalog_lookup_matches` `tests/test_mcp_server.py::test_req_mcp_2_discover_towns_returns_matches_with_explanations` `tests/test_mcp_server.py::test_req_mcp_2_discover_towns_reports_profile_errors` `tests/test_mcp_server.py::test_req_mcp_2_discover_towns_returns_coordinates_for_a_map` `tests/test_mcp_server.py::test_req_mcp_2_discover_towns_returns_null_when_the_catalog_has_no_coordinates` `tests/test_mcp_server.py::test_req_mcp_2_catalog_refuses_coordinates_that_are_not_a_point` | `tests/test_mcp_server.py::test_req_mcp_1_lifescape_mcp_serves_over_stdio` |
| FR19 | The compare_finalists tool runs the strict gate | `docs/architecture.md::MCP agent surface` | `src/lifescape/mcp_server.py::compare_finalists` | `tests/test_mcp_server.py::test_req_mcp_3_blocks_finalist_with_unknown_critical_evidence` `tests/test_mcp_server.py::test_req_mcp_3_repeated_comparison_returns_the_same_run` `tests/test_mcp_server.py::test_req_mcp_3_reports_unusable_requests` | `tests/test_mcp_server.py::test_req_mcp_3_blocks_finalist_with_unknown_critical_evidence` |
| FR20 | The explain_town tool reports a town's research | `docs/architecture.md::MCP agent surface` | `src/lifescape/mcp_server.py::explain_town` | `tests/test_mcp_server.py::test_req_mcp_4_explains_town_with_research_card_and_next_actions` `tests/test_mcp_server.py::test_req_mcp_4_reports_a_decision_ready_town` `tests/test_mcp_server.py::test_req_mcp_4_reports_a_missing_manifest` | `tests/test_mcp_server.py::test_req_mcp_4_explains_town_with_research_card_and_next_actions` |
| FR21 | The run_tool tool keeps the agent surface | `docs/architecture.md::MCP agent surface` | `src/lifescape/mcp_server.py::run_tool` | `tests/test_mcp_tool_door.py::test_req_mcp_5_lists_every_tool_with_its_arguments` `tests/test_mcp_tool_door.py::test_req_mcp_5_runs_a_tool_by_name_and_returns_its_own_result` `tests/test_mcp_tool_door.py::test_req_mcp_5_checks_arguments_against_the_tool_schema` `tests/test_mcp_tool_door.py::test_req_mcp_5_refuses_an_unknown_tool_and_names_the_tools` | `tests/test_mcp_tool_door.py::test_req_mcp_5_publishes_an_open_arguments_object_and_tells_the_agent` |
| NFR Performance | Catalog integrity verification and loading occur once | `docs/decisions/ADR-place-discovery-contract.md::Decision` | `src/lifescape/web.py::create_app` `src/lifescape/discovery.py::load_catalog` | `tests/test_discovery.py::test_release_budget_catalog_load_and_p95_search_latency` | `tests/test_web.py::test_discovery_bootstrap_describes_the_catalog_and_records_load_time` |
| NFR Reproducibility | The search profile, catalog version, normalization configuration, | `docs/decisions/ADR-place-discovery-contract.md::Invariants` | `src/lifescape/discovery.py::ALGORITHM_VERSION` `scripts/build_place_catalog.py::build` | `tests/test_discovery.py::test_repeat_search_is_byte_identical` `tests/test_catalog_build.py::test_encoding_is_deterministic` | `tests/test_web.py::test_discovery_recommendations_return_the_documented_body_without_running_evidence` |
| NFR Privacy | Search profiles and user decisions remain local. | `docs/decisions/ADR-place-discovery-contract.md::Migration and rollback` `docs/architecture.md::MCP agent surface` | `src/lifescape/web.py::recommend_places` `src/lifescape/static/scenario.js::save` `src/lifescape/store_db.py::DatabaseStore` `src/lifescape/mcp_server.py::create_server` `src/lifescape/templates/privacy.html` | `tests/test_web.py::test_discovery_recommendations_return_the_documented_body_without_running_evidence` `tests/test_store_per_user.py::test_req_user_1_hosted_tools_read_only_the_signed_in_users_records` `tests/test_delete_my_data.py::test_req_del_1_hosted_delete_removes_the_callers_rows_and_returns_counts` | `tests/test_user_journey.py::test_discovery_journey_from_example_town_to_recovered_shortlist` `tests/test_delete_my_data.py::test_req_del_2_privacy_says_records_are_stored_under_the_users_login` |
| NFR Local-state compatibility | The browser state uses integer schema_version: 1. | `docs/design/discovery-journey.md::State model` | `src/lifescape/static/scenario.js::migrate` `src/lifescape/static/scenario.js::validate` | `tests/test_user_journey.py::test_discovery_recovers_from_a_malformed_saved_search` | `tests/test_user_journey.py::test_discovery_keeps_an_older_catalog_snapshot_readable` |
| NFR Local-state corruption | JSON parse failure, missing required fields, invalid | `docs/design/discovery-journey.md::State model` | `src/lifescape/static/scenario.js::validate` `src/lifescape/static/scenario.js::load` | `tests/test_user_journey.py::test_discovery_recovers_from_a_malformed_saved_search` | `tests/test_user_journey.py::test_discovery_recovers_from_a_malformed_saved_search` |
| NFR Stale result display | A saved result snapshot retains the component | `docs/design/discovery-journey.md::State model` | `src/lifescape/static/app.js::whyPanel` `src/lifescape/static/app.js::renderMatches` | `tests/test_user_journey.py::test_discovery_keeps_an_older_catalog_snapshot_readable` | `tests/test_user_journey.py::test_discovery_keeps_an_older_catalog_snapshot_readable` |
| NFR Security | Search text is treated as untrusted input. | `docs/decisions/ADR-place-discovery-contract.md::Decision` | `src/lifescape/web.py::_validate_mutation_origin` `src/lifescape/web.py::BodyLimitMiddleware` `src/lifescape/static/app.js::escapeHtml` | `tests/test_web.py::test_discovery_recommendations_require_the_local_origin` `tests/test_web.py::test_discovery_recommendations_reject_bodies_over_64_kb_before_parsing` | `tests/test_user_journey.py::test_discovery_search_text_is_inert_untrusted_input` |
| NFR Accessibility | The complete search, refinement, shortlist, and handoff | `docs/design/discovery-journey.md::Accessibility` | `src/lifescape/static/app.js::setStep` `src/lifescape/static/app.css` | `tests/test_user_journey.py::test_discovery_text_meets_contrast_requirement` | `tests/test_user_journey.py::test_discovery_journey_is_keyboard_labelled_and_announced` |
| NFR Browser support | The journey works in the Playwright-managed Chromium | `docs/design/discovery-journey.md::Accessibility` | `src/lifescape/static/app.js::initialize` | `tests/test_user_journey.py::test_discovery_journey_from_example_town_to_recovered_shortlist` | `tests/test_user_journey.py::test_discovery_journey_from_example_town_to_recovered_shortlist` |
| NFR Compatibility | The application remains local-first and supports Python | `docs/engineering-standard.md` | `pyproject.toml` | `tests/test_packaging.py::test_installed_wheel_runs_benchmark_outside_checkout` | `tests/test_packaging.py::test_installed_wheel_runs_benchmark_outside_checkout` |
| NFR Evidence integrity | Existing strict configuration, source policy, missing-data, geography, | `docs/architecture.md::Evidence engine` | `src/lifescape/gates.py::evaluate_gates` `src/lifescape/pipeline.py::execute_run` | `tests/test_gates.py::test_gate_pass_fail_unknown_and_low_confidence_block` `tests/test_source_policy.py::test_tier_a_is_allowed` `tests/test_missing_data.py::test_missing_critical_metric_is_blocking_unknown` | `tests/test_reports.py::test_benchmark_vertical_slice_is_reproducible` |
| AC1 | uv run --extra dev pytest tests/test_product_contract.py confirms | n/a | n/a | n/a | `tests/test_product_contract.py::test_repository_surfaces_reference_the_approved_product_contract` |
| AC2 | uv run --extra dev pytest tests/test_discovery.py confirms | n/a | n/a | n/a | `tests/test_discovery.py::test_fixture_search_matches_hand_computed_order_and_totals` `tests/test_discovery.py::test_shipped_catalog_meets_the_fr4_coverage_floor` |
| AC3 | uv run --extra dev pytest tests/test_web.py -k | n/a | n/a | n/a | `tests/test_web.py::test_discovery_recommendations_return_the_documented_body_without_running_evidence` `tests/test_web.py::test_discovery_hosted_site_has_no_discovery_routes` `tests/test_web.py::test_discovery_requires_two_supported_targets_or_returns_422` |
| AC4 | uv run --extra dev pytest tests/test_user_journey.py -k | n/a | n/a | n/a | `tests/test_user_journey.py::test_discovery_journey_from_example_town_to_recovered_shortlist` |
| AC5 | uv run --extra dev pytest tests/test_user_journey.py -k | n/a | n/a | n/a | `tests/test_user_journey.py::test_evidence_handoff_runs_only_with_reviewed_evidence` |
| AC6 | uv run --extra dev pytest tests/test_source_policy.py tests/test_missing_data.py | n/a | n/a | n/a | `tests/test_source_policy.py::test_tier_c_is_never_decision_evidence` `tests/test_missing_data.py::test_missing_critical_metric_is_blocking_unknown` `tests/test_discovery.py::test_a_discovery_record_cannot_become_an_observation` |
| AC7 | uv run lifescape benchmark --output-dir outputs/benchmark produces | n/a | n/a | n/a | `tests/test_reports.py::test_benchmark_vertical_slice_is_reproducible` |
| AC8 | npm run quality:check passes with zero Ruff, | n/a | n/a | n/a | `tests/test_quality_config.py::test_quality_automation_matches_project_contract` |
| AC9 | npm run security:check reports zero production dependency | n/a | n/a | n/a | `tests/test_quality_config.py::test_gitleaks_runner_detects_secret_removed_from_worktree` |

## Field notes

- FR18 (BUI-2149): each `discover_towns` match and each `profile.exemplars` entry returns
  `latitude` and `longitude` from the packaged catalog, or `null` when the catalog has none, so
  Claude can draw a map in chat. The FR18 row traces the tests that prove both fields.
- FR16 (BUI-2199): the read-only hosted landing page (`src/lifescape/templates/landing.html`) has
  one static "Use it in Claude" section after the hero, with no inputs and no new routes. It links
  the desktop extension and skill from the README's "Install in Claude Desktop" steps and lists
  three example asks. `tests/test_landing_claude_section.py` checks the heading, the asks, and that
  every link matches the README.
- FR17 surface, hosted (BUI-2207): the hosted MCP server's OAuth (`src/lifescape/oauth.py::allowed_redirect`)
  also accepts ChatGPT's redirects, `https://chatgpt.com/connector_platform_oauth_redirect` and
  `https://chatgpt.com/connector/oauth/{callback_id}`, and still refuses every other non-Claude,
  non-loopback redirect. The metadata already listed S256, `/register` and auth method `none`, and
  tokens were already bound to the server's resource. `tests/test_oauth_chatgpt.py` proves all three
  (REQ-CHATGPT-1..3).
- FR17 surface, hosted, issuer (BUI-2557): the metadata sets
  `authorization_response_iss_parameter_supported`, and every authorization response to the client
  (the code redirect and each error redirect) carries `iss`, the metadata `issuer` (RFC 9207), so
  ChatGPT keeps its stable redirect. `tests/test_oauth_iss.py` proves it (REQ-ISS-1..3).
- Hosted store, per user (BUI-2211): `research_packets` and `run_report_indexes` have an `owner`
  column holding the signed-in user's token `sub` (`''` for no user). `src/lifescape/store_db.py::DatabaseStore`
  reads and writes only the caller's rows, so another user's packet or run ID reads as not found.
  A run ID hashes the run's inputs, so run indexes are keyed by (owner, run ID); packet IDs are
  random, and a save never replaces a packet another user owns. `src/lifescape/mcp_server.py::create_server`
  takes the user from the access token and refuses a hosted token with no subject. A database
  made before the column existed migrates once, in one transaction, and its rows go to
  `OWNER_GITHUB_LOGIN`; with rows and no owner set, the store refuses instead of guessing. Rows
  saved later with no user stay the no-user's rows. The stdio server has no user and is unchanged.
  `tests/test_store_per_user.py` proves it (REQ-USER-1..3).
- Hosted store, delete my data (BUI-2213): `src/lifescape/store_db.py::DatabaseStore.delete_user_data`
  deletes every `research_packets` and `run_report_indexes` row the user owns, in one
  transaction, and counts them; other users' rows stay. `src/lifescape/mcp_server.py::create_server`
  adds the `delete_my_data` tool only on the database store (the local files are the user's own);
  it takes the user from the access token, refuses a token with no subject, needs `confirm` true,
  and returns the user and both counts. The privacy page (`src/lifescape/templates/privacy.html`)
  says that with signup open any GitHub account can sign in, that each user's records are stored
  under their GitHub login and only they can read them, and that `delete_my_data` removes them.
  The landing page's "Use it in Claude" section and the README give
  `https://lifescape.buildproven.ai/api/mcp` as the claude.ai connector and keep the desktop
  extension as the local option. `tests/test_delete_my_data.py` proves it (REQ-DEL-1..3).
- Hosted signup open (BUI-2212): `src/lifescape/oauth.py::OAuthSettings` reads `LIFESCAPE_SIGNUP`.
  Unset or `owner`, only `OWNER_GITHUB_LOGIN` signs in (403 for anyone else); `open`, any GitHub
  login gets a code and tokens. `src/lifescape/oauth.py::OwnerAuthorizationServer` gives the owner
  the exact `OWNER_GITHUB_LOGIN` value as `sub` (BUI-2211 moved the owner's rows to it) and anyone
  else their login in lower case; closing signup again refuses every non-owner token and refresh.
  Any other value stops the server, and the hosted app answers 503 naming it.
  `src/lifescape/mcp_server.py::create_server` acts for the token's `sub` on every tool call and
  counts it: past `LIFESCAPE_DAILY_CALLS` (default 200, `src/lifescape/mcp_server.py::daily_calls_from_env`)
  calls in one UTC day, the next call is refused until the next UTC day with a message naming the
  limit. `run_tool` counts once, not again for the tool it runs. The count is kept in the database
  every replica shares (`src/lifescape/store_db.py::DatabaseStore.count_call`, table
  `daily_tool_calls`, only the current day kept), or in the process for another store. The stdio
  server has no user and no limit. `tests/test_oauth_open_signup.py` proves it (REQ-SIGNUP-1..3).

- FR16 surface, demo layout (BUI-2209): the hero stamp in `src/lifescape/static/demo.css`
  (`.decision-answer::after`) uses the CSS escape `\A` with `white-space: pre`, so it reads
  "LEAD" and "CANDIDATE" on two lines, and it sits in the answer column's empty top padding, clear
  of the headline; at 1100 px and less it stays hidden. The "How this field was found." section
  (`.path`) joins the shared `width: var(--page); margin: 0 auto` gutter rule with `.ranking`.
  `tests/test_demo_layout.py` checks the CSS, that every top-level demo section (except the
  full-bleed `.demo-cta`) keeps the gutter, and, in Chromium at 1101–1920 px, that the stamp
  overlaps no hero text and `.path` lines up with `.ranking`.
- NFR Privacy, hosted (BUI-2165): the local app still keeps search profiles and user decisions on
  the device (browser state and the local files). The hosted MCP server does not: it stores
  research packets and run report indexes in the deployment owner's own database, under each
  signed-in user's GitHub login, and `delete_my_data` removes them. The NFR Privacy row therefore
  traces both surfaces: the local boundary (ADR, `src/lifescape/static/scenario.js::save`) and the
  hosted store (`src/lifescape/store_db.py::DatabaseStore`, `src/lifescape/templates/privacy.html`).
  `tests/test_traceability_privacy.py` proves the row does so (REQ-PRIV-1..2). The quoted PRD
  text is unchanged: the approved PRD is the owner's decision to amend, not this table's.
- FR17 surface, plugin marketplace (BUI-2236): the public repository is its own one-plugin
  marketplace. `.claude-plugin/marketplace.json` names the marketplace `lifescape` (owner
  `BuildProven`) and lists one plugin, `lifescape`, with `"source": "./"` (the repository root)
  and the description from `.claude-plugin/plugin.json`. The README tells Claude Code users to run
  `/plugin marketplace add buildproven/lifescape` then `/plugin install lifescape@lifescape`, and
  claude.ai users to add the connector URL `https://lifescape.buildproven.ai/api/mcp`.
  `tests/test_plugin.py` proves it (REQ-MARKET-1..3), and checks that the entry name stays equal
  to the `plugin.json` name.
