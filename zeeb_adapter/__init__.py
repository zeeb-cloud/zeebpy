"""zeebpy's adapter for a host's framework port.

:mod:`zeeb_adapter.adapter` implements the port's operations for a zeebpy
project; :mod:`zeeb_adapter.shapes` holds the neutral shapes they take and
return. The package imports nothing of the host.

``framework-port.toml`` (the repository root; ``zeeb_adapter/framework-port.toml``
in the wheel) is the manifest a host reads without importing any of this.
"""

from __future__ import annotations

#: The ``zeeb_agents`` exports the adapter does not call, because the port has no
#: operation for them. Every export is either called by
#: :mod:`zeeb_adapter.adapter` or named here (``tests/test_agents_exports_partition.py``),
#: so a new export forces a decision instead of drifting past unnoticed.
AGENT_FUNCTIONS_WITHOUT_PORT_OPERATION: frozenset[str] = frozenset(
    {
        # A host implements these for every framework (a file is a file, a SELECT
        # is a SELECT), so the library's own versions are never called.
        "read_file",
        "write_file",
        "edit_file",
        "delete_file",
        "list_files",
        "search_code",
        "get_env",
        "set_env",
        "delete_env",
        "add_dependency",
        "run_query",
        "list_tables",
        "describe_table",
        "check_system_health",
        "export_openapi",
        "get_model_json_schema",
        # Not operations: the result envelope, the doc URI table, the library's
        # own configuration hooks.
        "AgentResult",
        "RESOURCE_URIS",
        "configure",
        "set_project_resolver",
        # Superseded by the port: the project snapshot answers the list calls, the
        # scaffold serves /health, a resource is exposed whole rather than piece by piece.
        "create_health_endpoint",
        "generate_crud",
        "get_cors_config",
        "get_project_structure",
        "list_all_routes",
        "list_apps",
        "list_endpoints",
        "rename_app",
        "replace_model_fields",
        "update_model",
        # In-place source surgery: a host's file edit does the same without a
        # per-artifact vocabulary.
        "set_class_attribute",
        "set_class_method",
        # The adapter writes settings itself: the library's version writes only
        # scalars to keys that already exist, and reads when the value is None.
        "manage_settings",
        # The framework CLI is not a port operation; a shell reaches it.
        "run_management_command",
        # A migration's source is a file, and what unapplying one does is the
        # rollback plan's to say.
        "show_migration",
        # Project creation belongs to the host's lifecycle.
        "create_project",
        # Internal wiring the adapter's expose/create operations perform themselves.
        "install_app",
        "wire_app_urls",
        # Superseded by richer operations or aliases of one.
        "delete_field",  # alias of remove_field
        "edit_feature",  # alias of change_feature
        "get_project_info",
        "read_signal_receiver",
        "update_signal_receiver",
        "list_model_signals",
        "clear_logs",
        # A search through the log is a shell's (grep over logs/app.log).
        "search_logs",
        # The intent layer is a host's own; zeebpy's copies stay exported.
        "get_started",
        "bootstrap_project",
        "configure_auth",
        "plan_feature",
        "apply_plan",
        "build_feature",
        "change_feature",
        "verify_project",
        "diagnose_problem",
        "regenerate_tests",
        "list_features",
        "deactivate_feature",
        "activate_feature",
        "delete_feature",
        # A host serves its own reference and discovery surface for these.
        "get_project_reference",
        "get_openapi_url",
        "list_capabilities",
        # Doc getters: a host serves the docs as resources instead.
        "get_resource",
        "get_principles_doc",
        "get_capabilities_doc",
        "get_project_lifecycle_doc",
        "get_backend_generation_doc",
        "get_frontend_generation_doc",
        "get_deployment_doc",
        "get_recipes_doc",
        "get_error_recovery_doc",
    }
)

__all__ = ["AGENT_FUNCTIONS_WITHOUT_PORT_OPERATION"]
