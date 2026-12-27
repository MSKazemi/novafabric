/**
 * This file was auto-generated from api/openapi.yaml by
 * scripts/generate-types.mjs (openapi-typescript). Do not edit by hand —
 * run `npm run generate:types` instead. Drift is gated by
 * `npm run check:drift`.
 */
export interface paths {
    "/.well-known/mcp.json": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Mcp Server Card */
        get: operations["mcp_server_card__well_known_mcp_json_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/health": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Health */
        get: operations["health_health_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/scim/v2/Groups": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List Groups
         * @description One page of groups, by displayName.
         *
         *     A page may hold fewer than ``count`` groups (:data:`MAX_PAGE_MEMBERS`): the next
         *     one starts at ``startIndex`` + ``itemsPerPage``.
         */
        get: operations["list_groups_scim_v2_Groups_get"];
        put?: never;
        /** Create Group */
        post: operations["create_group_scim_v2_Groups_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/scim/v2/Groups/{group_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Get Group */
        get: operations["get_group_scim_v2_Groups__group_id__get"];
        /**
         * Put Group
         * @description RFC 7644 §3.5.1 full replace of a Group.
         *
         *     ``displayName`` and ``members`` are replaced atomically (one transaction);
         *     role reconciliation then runs for every member added, removed, or kept —
         *     exactly as PATCH does: new members of a mapped group gain the role, removed
         *     members lose only SCIM-owned grants (ADR-0190), and a revoke that would
         *     remove the last admin surfaces as a SCIM 409 (ADR-0060). A blank new
         *     ``displayName`` is a 400, except when a member is removed: that is applied, and
         *     the group keeps its name.
         */
        put: operations["put_group_scim_v2_Groups__group_id__put"];
        post?: never;
        /** Delete Group */
        delete: operations["delete_group_scim_v2_Groups__group_id__delete"];
        options?: never;
        head?: never;
        /** Patch Group */
        patch: operations["patch_group_scim_v2_Groups__group_id__patch"];
        trace?: never;
    };
    "/scim/v2/ResourceTypes": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Resource Types */
        get: operations["resource_types_scim_v2_ResourceTypes_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/scim/v2/Schemas": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Schemas */
        get: operations["schemas_scim_v2_Schemas_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/scim/v2/ServiceProviderConfig": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Service Provider Config */
        get: operations["service_provider_config_scim_v2_ServiceProviderConfig_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/scim/v2/Users": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** List Users */
        get: operations["list_users_scim_v2_Users_get"];
        put?: never;
        /** Create User */
        post: operations["create_user_scim_v2_Users_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/scim/v2/Users/{user_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Get User */
        get: operations["get_user_scim_v2_Users__user_id__get"];
        /**
         * Put User
         * @description Replace a user (RFC 7644, section 3.5.1).
         *
         *     `externalId`, `displayName` and `emails` are cleared when they are absent. `active: false`
         *     de-provisions the user as a `PATCH` does; without `active` the user stays as it is. The
         *     `userName` cannot change: another one is a 400, except with `active: false`, which counts
         *     and keeps the stored name. Upper and lower case in it are the same.
         */
        put: operations["put_user_scim_v2_Users__user_id__put"];
        post?: never;
        /** Delete User */
        delete: operations["delete_user_scim_v2_Users__user_id__delete"];
        options?: never;
        head?: never;
        /** Patch User */
        patch: operations["patch_user_scim_v2_Users__user_id__patch"];
        trace?: never;
    };
    "/v0/admin/flush-jwks": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Flush Jwks
         * @description Flush the JWKS cache so the next request re-fetches from the issuer.
         *
         *     Requires admin role.
         */
        post: operations["flush_jwks_v0_admin_flush_jwks_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/admin/offline-tokens/{token_id}/revoke": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Revoke Offline Token
         * @description Revoke an offline token (its ``jti``) in this server's registry (admin only).
         *
         *     Every offline-token request checks this store, so the revocation takes effect
         *     on the next call even when the server holds only the public key and never
         *     saw the token issued. Idempotent: revoking again returns 200 and keeps the
         *     first record (``already_revoked: true``). No issue record is required.
         */
        post: operations["revoke_offline_token_v0_admin_offline_tokens__token_id__revoke_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/admin/roles": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List Roles
         * @description List all role assignments (admin only).
         */
        get: operations["list_roles_v0_admin_roles_get"];
        put?: never;
        /**
         * Assign Role
         * @description Assign a role to a subject (idempotent). Admin only.
         */
        post: operations["assign_role_v0_admin_roles_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/admin/roles/{subject}/{role}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        post?: never;
        /**
         * Revoke Role
         * @description Revoke a role from a subject.
         *
         *     Returns 404 if the assignment did not exist.
         *     Returns 409 if revoking would leave the system with no admin path (lockout guard).
         */
        delete: operations["revoke_role_v0_admin_roles__subject___role__delete"];
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/api-keys": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List Api Keys
         * @description List API keys (admin only) — metadata only, never secrets or hashes.
         */
        get: operations["list_api_keys_v0_api_keys_get"];
        put?: never;
        /**
         * Create Api Key
         * @description Create an API key (admin only). The key is returned ONCE and never stored.
         */
        post: operations["create_api_key_v0_api_keys_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/api-keys/{key_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        post?: never;
        /**
         * Revoke Api Key
         * @description Revoke an API key by key_id (admin only) — effective on the next request.
         */
        delete: operations["revoke_api_key_v0_api_keys__key_id__delete"];
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/api-keys/{key_id}/rotate": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Rotate Api Key
         * @description Rotate an API key (admin only). The successor is returned ONCE.
         *
         *     Both keys stay valid for the bounded overlap window; the predecessor
         *     auto-revokes at verify time once the window elapses (ADR-0193 D3).
         */
        post: operations["rotate_api_key_v0_api_keys__key_id__rotate_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/assets": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List assets
         * @description List assets — keyset (seek) pagination, ADR-0206 P2 (experimental).
         *
         *     Order is pinned to ``created_at DESC, id DESC``; ``next_cursor`` is an
         *     opaque v1 keyset cursor naming the page's last asset, so registrations
         *     between pages neither repeat nor skip a surviving asset. A non-empty
         *     cursor that fails strict decoding is a 400 ``invalid_cursor`` (it used to
         *     restart silently at page one). Legacy ``{"offset": N}`` cursors are served
         *     by the old path for one deprecation cycle (ADR-0188) with a
         *     ``Deprecation: true`` header. Cursors are not bound to the filters: reuse a
         *     cursor only with the ``asset_type``/``status`` it was issued under.
         */
        get: operations["listAssets"];
        put?: never;
        /**
         * Register an asset from a YAML spec
         * @description Registers a new asset version. It always enters as `development`; a spec that declares any other `status` is refused with 422 `registration_status_not_allowed` (move it with the promote route, which runs the promotion gates). A version that was ever in production cannot be registered again (409).
         */
        post: operations["createAsset"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/assets/{asset_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Get an asset by UUID */
        get: operations["getAsset"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/assets/{asset_id}/promote": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        /** Promote an asset to a new lifecycle status */
        put: operations["promoteAsset"];
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/auth/saml/acs": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Assertion Consumer Service
         * @description Assertion Consumer Service (HTTP-POST binding).
         *
         *     Refuses (501) unless the experimental ACS is opted in. When enabled: verify
         *     the XML-DSIG signature and parse under an XXE-hardened parser (V1/V2/V10),
         *     apply the policy rules (V3–V9, V11), map attributes to roles and resolve the
         *     subject. Any failure rejects with 401. A verified assertion is answered 501
         *     ``saml_session_unavailable``: the server has no session credential for a SAML
         *     login yet (review server-12). Error messages never carry assertion contents
         *     (the closed audit rule).
         */
        post: operations["assertion_consumer_service_v0_auth_saml_acs_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/auth/saml/login": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Sp Initiated Login
         * @description SP-initiated SSO entry point.
         *
         *     Refuses (501) unless the experimental ACS is opted in (a flow whose assertion
         *     could never be verified would strand the user at the IdP). When enabled,
         *     redirects (302) to the IdP SSO URL with a deflated, base64-encoded
         *     ``SAMLRequest`` (HTTP-Redirect binding).
         */
        get: operations["sp_initiated_login_v0_auth_saml_login_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/auth/saml/metadata": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Sp Metadata
         * @description Emit this SP's SAML metadata XML (entity ID, ACS URL, SP cert).
         *
         *     Read-only, unauthenticated (metadata is public by design), no side effects.
         */
        get: operations["sp_metadata_v0_auth_saml_metadata_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/capsules": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List run capsules
         * @description List capsules — keyset (seek) pagination, ADR-0206 P1 (experimental).
         *
         *     Sort order is pinned to ``created_at DESC, run_id DESC``; ``next_cursor``
         *     is an opaque v1 keyset cursor. Legacy ``{"offset": N}`` cursors are still
         *     served by the old materialized path for one deprecation cycle (ADR-0188)
         *     and carry a ``Deprecation: true`` response header. A non-empty cursor
         *     that fails strict decoding is a 400 ``invalid_cursor``.
         *
         *     An item whose capsule has a seal that does not verify carries
         *     ``seal_invalid: true``.
         */
        get: operations["listCapsules"];
        put?: never;
        /**
         * Upload a run capsule archive
         * @description Accept a capsule ZIP, spool it to disk, unpack it under the capsule_dir.
         *
         *     ADR-0203 P1 (experimental): the body is size-capped (413
         *     ``payload_too_large``), streamed to a disk spool in bounded chunks,
         *     guarded against zip bombs and ``..``-traversal members (422
         *     ``zip_guard_violation``), extracted member-by-member into a temp
         *     directory, and published atomically via rename — a failed request never
         *     leaves a partial ``capsule_dir/<run_id>``. A full store answers 507
         *     ``storage_full``, a read-only one 503 ``storage_not_writable``.
         */
        post: operations["uploadCapsule"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/capsules/bulk-delete": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Bulk Delete Capsules
         * @description Bounded bulk delete with per-item outcomes (ADR-0206 D3, experimental).
         *
         *     Batch size is capped by ``server.bulk.max_items`` (default 100, ceiling
         *     1000) — an oversized batch is a 422 before any work. Each id runs the
         *     full single-delete pipeline; outcomes are reported per item
         *     (``deleted | held | not_found | invalid_id | duplicate | error``), with
         *     no transactional rollback — partial progress is visible, not undone.
         *     ``dry_run`` returns the identical report while deleting nothing.
         */
        post: operations["bulk_delete_capsules_v0_capsules_bulk_delete_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/capsules/{run_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Get a run capsule by run_id */
        get: operations["getCapsule"];
        put?: never;
        post?: never;
        /**
         * Delete Capsule
         * @description Delete one capsule — admin-only, hold-refusing, audited (ADR-0206 D2).
         *
         *     Legal holds always win: any unreleased hold in any registry refuses with
         *     409 ``legal_hold_active`` (holds are registry-global today — documented
         *     limit), and there is no force override. A capsule inside any registry's
         *     retention window refuses with 409 ``retention_window_active`` (``nova
         *     capsule delete --force`` skips that check). An unexpired WORM lock refuses
         *     with 409 ``worm_hold``; a NovaSeal-sealed capsule with 409
         *     ``sealed_capsule`` (unless ``NOVAFABRIC_ALLOW_SEALED_DELETE=1``). Capsule
         *     and index rows are removed in a recoverable order (see
         *     ``capsule_delete.execute_delete``); a failure midway restores the capsule
         *     (500, or 507 when the volume is full: even a delete needs a little space for its
         *     marker and its audit entry). A delete whose process was killed is finished by
         *     calling this again, after the same checks and under the same lock as ``nova
         *     capsule delete``.
         *     Deleting an already-deleted id is a 404 (delete is evidenced, not
         *     idempotent-silent).
         */
        delete: operations["delete_capsule_v0_capsules__run_id__delete"];
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/capsules/{run_id}/scores": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Append an externally-computed score to a capsule
         * @description Append one externally-computed score to the capsule.
         *
         *     It goes to ``scores.jsonl``, or to the score store when the capsule is sealed.
         *
         *     ADR-0119 D2: the same validation core as the local SDK/CLI, exposed over the
         *     v0.7 REST API. Append-only and fail-closed (a rejection writes nothing);
         *     idempotent by ``score_id`` (identical replay → 200, no second line). The
         *     ``scores:write`` capability maps to the ``writer`` role in the shipped RBAC
         *     model; the authenticated principal is recorded in the ``submission`` block so
         *     *who submitted* stays distinguishable from *what evaluator produced the value*.
         */
        post: operations["submitCapsuleScore"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/evidence": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Export a capsule as an Evidence Bundle */
        post: operations["exportEvidence"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/evidence/{bundle_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Get evidence-bundle metadata */
        get: operations["getEvidenceBundle"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/evidence/{bundle_id}/download": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Download an evidence bundle ZIP */
        get: operations["downloadEvidenceBundle"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/lineage/blast-radius": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Blast Radius
         * @description What depends on *ref*. A bare ``name@version`` finds a local asset.
         *
         *     An empty ``nodes`` means "nothing depends on it" only when ``known`` is true.
         *     ``known`` is false for a ref the graph does not hold, and null for a caller
         *     limited to a workspace when there are no nodes: lineage records no workspace.
         */
        get: operations["blast_radius_v0_lineage_blast_radius_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/lineage/nodes": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List Lineage Nodes
         * @description List lineage nodes — keyset (seek) pagination, ADR-0206 P2 (experimental).
         *
         *     Order is pinned to ``node_id ASC`` (the primary key, so the seek is
         *     index-satisfiable without a new index). ``next_cursor`` is the shared v1
         *     keyset cursor (``server/pagination.py``) with ``k = [null, node_id]`` —
         *     the first slot is unused because the order has one column; a v1 cursor
         *     whose first slot is non-null (e.g. a capsules cursor) is rejected.
         *     Legacy ``{"offset": N}`` cursors are served for one deprecation cycle
         *     (ADR-0188) with a ``Deprecation: true`` header. ``total`` is present on
         *     the first page and on legacy pages only. A malformed cursor is a 400
         *     ``invalid_cursor`` (it used to restart silently at offset 0).
         */
        get: operations["list_lineage_nodes_v0_lineage_nodes_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/lineage/provenance": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Provenance
         * @description What *ref* was derived from. A bare ``name@version`` finds a local asset.
         *
         *     An empty ``nodes`` means "no ancestors" only when ``known`` is true. ``known``
         *     is false for a ref the graph does not hold, and null for a caller limited to a
         *     workspace when there are no nodes: lineage records no workspace.
         */
        get: operations["provenance_v0_lineage_provenance_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/lineage/replay-chain": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Replay Chain
         * @description The runs *run_id* was replayed from.
         *
         *     An empty ``chain`` means "not a replay" only when ``known`` is true. ``known``
         *     is false for a run the graph does not hold, and null for a caller limited to a
         *     workspace when there is no chain: lineage records no workspace.
         */
        get: operations["replay_chain_v0_lineage_replay_chain_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/orgs": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List Orgs
         * @description List all organizations (admin only).
         */
        get: operations["list_orgs_v0_orgs_get"];
        put?: never;
        /**
         * Create Org
         * @description Create an organization (admin only).
         *
         *     The start-up check (``check_multi_org_shared_store``) refuses to serve more than one
         *     organization from a capsule store that is not partitioned by organization. This
         *     applies the same rule while running, so an organization created after the start
         *     cannot make the server refuse its next restart:
         *
         *     * capsules in an object store: a single organization only (501);
         *     * the filesystem store: a second organization needs
         *       ``i_accept_shared_capsule_store`` (409 ``shared_capsule_store_not_acknowledged``).
         */
        post: operations["create_org_v0_orgs_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/orgs/{org_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get Org
         * @description Fetch one organization (admin only).
         */
        get: operations["get_org_v0_orgs__org_id__get"];
        put?: never;
        post?: never;
        /**
         * Delete Org
         * @description Delete an empty organization (admin only).
         *
         *     404 if unknown; 409 if it still contains workspaces or memberships.
         */
        delete: operations["delete_org_v0_orgs__org_id__delete"];
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/replays": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Schedule Replay */
        post: operations["schedule_replay_v0_replays_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/replays/{replay_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Get Replay */
        get: operations["get_replay_v0_replays__replay_id__get"];
        put?: never;
        post?: never;
        /** Cancel Replay */
        delete: operations["cancel_replay_v0_replays__replay_id__delete"];
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/replays/{replay_id}/events": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Replay Events
         * @description Replay progress. The stream ends if the credential stops being accepted.
         *
         *     Progress events are numbered with `id`. The last event names the final state
         *     (`completed`, `failed` or `cancelled`) and has the `id` `end`. A standard
         *     client reconnects whenever a stream ends: resuming a finished replay after
         *     `end`, or after its last numbered event, is answered 204, which stops it.
         */
        get: operations["replay_events_v0_replays__replay_id__events_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/runs/suggest-register": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get Registration Suggestions
         * @description Aggregate asset registration suggestions across the most recent capsules.
         *
         *     Skips assets already present in the registry — the configured one, or the
         *     default registry when ``server.db_path`` is unset (``db_path`` is then
         *     ``None``, which the engine reads as "do not filter"). ``total_capsules_analyzed``
         *     is the number of capsules read, at most ``capsule_limit``. 413 when a file of one
         *     of them is over a read limit: suggestions from the others would read as complete.
         */
        get: operations["get_registration_suggestions_v0_runs_suggest_register_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/seal/policy": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get Seal Policy
         * @description Return the latest promotion policy predicate, or 404 if none exists.
         */
        get: operations["get_seal_policy_v0_seal_policy_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/seal/{capsule_id}/proposals": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List Seal Proposals
         * @description List all proposals for a capsule with their approval status.
         *
         *     ``capsule_id`` names a directory of the promote bundle store, so it must be
         *     one safe path segment (no ``..``, separator or NUL): 400 otherwise, before
         *     the store is read. More than ``MAX_LIST_ROWS`` of them are a 413: the answer is a
         *     bare array, which cannot say that it is cut.
         */
        get: operations["list_seal_proposals_v0_seal__capsule_id__proposals_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/seal/{capsule_id}/verify": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Verify Seal Chain
         * @description Run the five-check SoD verifier for a capsule's promote bundles.
         *
         *     The proposal's signed capsule digest is recomputed from the server's capsule
         *     (review cli-b-01): content changed since the proposal, or a capsule the server
         *     does not hold, fails with ``exit_code`` 10. With another capsule store the
         *     capsule is lent as a checked temporary copy: 503 when the store does not
         *     answer, 500 when what it holds fails a check, never the local directory.
         */
        post: operations["verify_seal_chain_v0_seal__capsule_id__verify_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/service-accounts": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List Service Accounts
         * @description List service accounts (admin only). Tokens are never included.
         */
        get: operations["list_service_accounts_v0_service_accounts_get"];
        put?: never;
        /**
         * Create Service Account
         * @description Create a service account and mint its offline token (admin only).
         *
         *     The token is returned ONCE in this response and is not retrievable later.
         *     It carries no roles of its own — effective roles come from the account's
         *     workspace/org memberships or global role assignments (ADR-0178 I3).
         */
        post: operations["create_service_account_v0_service_accounts_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/service-accounts/{account_id}/disable": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Disable Service Account
         * @description Disable a service account and revoke its outstanding token (admin only).
         *
         *     The token minted at creation (``token_jti``) is revoked in two places: the
         *     server registry (``offline_token_revocations``, A13), which every
         *     offline-token request checks, and the ``token_audit`` file beside the key
         *     when that file has a record of it. Independently, the disabled flag is
         *     checked at token verification time (spec I4). Tokens minted for the same
         *     subject outside this API (``nova server issue-token --subject svc:<name>``)
         *     are unknown here; the disabled flag still blocks them.
         */
        post: operations["disable_service_account_v0_service_accounts__account_id__disable_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/usage": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get Usage
         * @description Per-workspace usage for one period (default: current UTC period).
         */
        get: operations["get_usage_v0_usage_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/usage/export": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Export Usage
         * @description Chargeback export of per-workspace usage as CSV or NDJSON (ADR-0208 P3).
         *
         *     Same rows, ordering, formula-injection-safe cells and 120-period bound as
         *     ``nova server usage export``: finalized periods from rollups (``final``),
         *     others from live counters (``provisional``). Admin/auditor see every
         *     workspace; any other principal only its ADR-0178 membership workspaces
         *     (filtering, not 403). Read-only: the registry is opened ``mode=ro``.
         */
        get: operations["export_usage_v0_usage_export_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/version": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Version */
        get: operations["version_v0_version_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/webhooks": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List Webhooks
         * @description List subscriptions (admin, auditor) — metadata only, never secrets.
         */
        get: operations["list_webhooks_v0_webhooks_get"];
        put?: never;
        /**
         * Create Webhook
         * @description Create a subscription (admin only). The signing secret is returned ONCE.
         */
        post: operations["create_webhook_v0_webhooks_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/webhooks/{hook_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get Webhook
         * @description Get one subscription (admin, auditor); unknown → 404.
         */
        get: operations["get_webhook_v0_webhooks__hook_id__get"];
        put?: never;
        post?: never;
        /**
         * Delete Webhook
         * @description Delete a subscription (admin only); delivery rows remain until pruned.
         */
        delete: operations["delete_webhook_v0_webhooks__hook_id__delete"];
        options?: never;
        head?: never;
        /**
         * Update Webhook
         * @description Update url/description/event_types/workspace/disabled (admin only).
         *
         *     The signing secret is NOT updatable (400) — rotate is P2 (ADR-0205 D2).
         */
        patch: operations["update_webhook_v0_webhooks__hook_id__patch"];
        trace?: never;
    };
    "/v0/webhooks/{hook_id}/deliveries": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List Deliveries
         * @description Cursor-paginated delivery-attempt log, newest first (admin, auditor).
         *
         *     The cursor is parsed strictly (ADR-0206): a malformed, negative or foreign
         *     cursor is a 400 ``invalid_cursor``. It used to restart silently at
         *     offset 0, and a negative offset returned the log's tail with a
         *     ``next_cursor`` that skipped every row before it.
         */
        get: operations["list_deliveries_v0_webhooks__hook_id__deliveries_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/webhooks/{hook_id}/deliveries/{delivery_id}/redeliver": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Redeliver
         * @description Re-enqueue a terminal-failed delivery (admin). Non-terminal → 409.
         */
        post: operations["redeliver_v0_webhooks__hook_id__deliveries__delivery_id__redeliver_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/webhooks/{hook_id}/ping": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Ping Webhook
         * @description Send a synthetic ``webhook.ping`` through the full delivery path (admin).
         */
        post: operations["ping_webhook_v0_webhooks__hook_id__ping_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/workspaces": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List Workspaces
         * @description List workspaces, optionally filtered by org (admin only).
         */
        get: operations["list_workspaces_v0_workspaces_get"];
        put?: never;
        /**
         * Create Workspace
         * @description Create a workspace in an organization (admin only).
         */
        post: operations["create_workspace_v0_workspaces_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/workspaces/{ws_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get Workspace
         * @description Fetch one workspace with its memberships (admin only).
         *
         *     At most 10,000 memberships; ``memberships_truncated`` says some are left out.
         */
        get: operations["get_workspace_v0_workspaces__ws_id__get"];
        put?: never;
        post?: never;
        /**
         * Delete Workspace
         * @description Delete an empty workspace (admin only). 409 if it has memberships.
         */
        delete: operations["delete_workspace_v0_workspaces__ws_id__delete"];
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/workspaces/{ws_id}/memberships": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Grant Membership
         * @description Grant a workspace-scoped role binding (admin only). Idempotent.
         */
        post: operations["grant_membership_v0_workspaces__ws_id__memberships_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/v0/workspaces/{ws_id}/memberships/{principal}/{role}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        post?: never;
        /**
         * Revoke Membership
         * @description Revoke a workspace-scoped role binding (admin only). 404 if absent.
         */
        delete: operations["revoke_membership_v0_workspaces__ws_id__memberships__principal___role__delete"];
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
}
export type webhooks = Record<string, never>;
export interface components {
    schemas: {
        /** ApiKeyCreated */
        ApiKeyCreated: {
            api_key: components["schemas"]["ApiKeyRecord"];
            /**
             * Key
             * @description The full key. Shown once, never stored.
             */
            key: string;
            /** Note */
            note: string;
        };
        /** ApiKeyListResponse */
        ApiKeyListResponse: {
            /** Api Keys */
            api_keys: components["schemas"]["ListedApiKey"][];
            /**
             * Total
             * @description The number of keys in this answer.
             */
            total: number;
            /**
             * Truncated
             * @description True when there are more rows than the 10,000 this route returns.
             */
            truncated: boolean;
        };
        /**
         * ApiKeyRecord
         * @description API-key metadata. The key itself is only in the answer that created it.
         */
        ApiKeyRecord: {
            /** Created At */
            created_at: string;
            /** Expires At */
            expires_at: string | null;
            /** Key Id */
            key_id: string;
            /** Owner */
            owner: string;
            /** Revoked At */
            revoked_at: string | null;
            /** Roles */
            roles: string[];
            /** Workspace */
            workspace: string | null;
        };
        /** ApiKeyRevoked */
        ApiKeyRevoked: {
            /** Key Id */
            key_id: string;
            /** Ok */
            ok: boolean;
            /** Revoked */
            revoked: boolean;
        };
        /** ApiKeyRotated */
        ApiKeyRotated: {
            api_key: components["schemas"]["RotatedApiKeyRecord"];
            /**
             * Key
             * @description The successor's full key. Shown once, never stored.
             */
            key: string;
            /** Note */
            note: string;
            /** Overlap Seconds */
            overlap_seconds: number;
            /**
             * Rotate Expires At
             * @description When the replaced key stops working.
             */
            rotate_expires_at: string;
        };
        /**
         * AssetDetail
         * @description A single asset with its spec and promotion provenance.
         */
        AssetDetail: {
            asset_type: components["schemas"]["AssetType"];
            /** Created At */
            created_at: string;
            /**
             * Forced Promotion
             * @default false
             */
            forced_promotion: boolean;
            /** Git Commit Sha */
            git_commit_sha?: string | null;
            /** Id */
            id: string;
            /** Name */
            name: string;
            /** Promoted At */
            promoted_at?: string | null;
            /** Promoted By */
            promoted_by?: string | null;
            /**
             * Spec Json
             * @description Raw JSON-serialized asset spec.
             */
            spec_json?: string | null;
            status: components["schemas"]["AssetStatus"];
            /**
             * Version
             * @description SemVer string.
             */
            version: string;
        };
        /**
         * AssetListResponse
         * @description ``GET /v0/assets``.
         */
        AssetListResponse: {
            /** Items */
            items: components["schemas"]["AssetSummary"][];
            /**
             * Next Cursor
             * @description Opaque cursor for the next page; null when no more pages.
             */
            next_cursor?: string | null;
            /**
             * Total
             * @description Total count of matching items, without pagination applied. Present on the first page only; keyset pages omit it by design.
             */
            total?: number | null;
        };
        /**
         * AssetStatus
         * @enum {string}
         */
        AssetStatus: "development" | "validated" | "pending_approval" | "staging" | "production" | "archived";
        /**
         * AssetSummary
         * @description One asset as returned by the list endpoint.
         */
        AssetSummary: {
            asset_type: components["schemas"]["AssetType"];
            /** Created At */
            created_at: string;
            /** Git Commit Sha */
            git_commit_sha?: string | null;
            /** Id */
            id: string;
            /** Name */
            name: string;
            /** Promoted At */
            promoted_at?: string | null;
            status: components["schemas"]["AssetStatus"];
            /**
             * Version
             * @description SemVer string.
             */
            version: string;
        };
        /**
         * AssetType
         * @enum {string}
         */
        AssetType: "model" | "agent" | "prompt" | "tool" | "dataset" | "evaluation" | "deployment";
        /** AssignRoleRequest */
        AssignRoleRequest: {
            role: components["schemas"]["Role"];
            /** Subject */
            subject: string;
        };
        /** Body_uploadCapsule */
        Body_uploadCapsule: {
            /**
             * Capsule
             * Format: binary
             */
            capsule: string;
        };
        /**
         * BulkDeleteRequest
         * @description Body of ``POST /v0/capsules/bulk-delete`` (spec bulk-ops-pagination-v0).
         */
        BulkDeleteRequest: {
            /**
             * Dry Run
             * @default false
             */
            dry_run: boolean;
            /** Run Ids */
            run_ids?: string[];
        };
        /** BulkDeleteResponse */
        BulkDeleteResponse: {
            /**
             * Audit Errors
             * @description Present when audit entries could not be written: how many.
             */
            audit_errors?: number | null;
            /**
             * Not Erased
             * @description Present when a store may still hold rows of a deleted run.
             */
            not_erased?: string[] | null;
            /** Results */
            results: components["schemas"]["BulkDeleteResult"][];
            summary: components["schemas"]["BulkDeleteSummary"];
        };
        /** BulkDeleteResult */
        BulkDeleteResult: {
            /**
             * Code
             * @description Present on `held` and `error`.
             */
            code?: string | null;
            /** Message */
            message?: string | null;
            /**
             * Outcome
             * @enum {string}
             */
            outcome: "deleted" | "held" | "not_found" | "invalid_id" | "duplicate" | "error";
            /** Residue */
            residue?: string | null;
            /** Run Id */
            run_id: string;
        };
        /** BulkDeleteSummary */
        BulkDeleteSummary: {
            /** Deleted */
            deleted: number;
            /** Dry Run */
            dry_run: boolean;
            /** Duplicate */
            duplicate: number;
            /** Errors */
            errors: number;
            /** Held */
            held: number;
            /** Invalid Id */
            invalid_id: number;
            /** Not Found */
            not_found: number;
            /** Requested */
            requested: number;
        };
        /**
         * BundleSummary
         * @description Evidence-bundle metadata.
         */
        BundleSummary: {
            /** Bundle Id */
            bundle_id: string;
            /** Bundle Path */
            bundle_path?: string | null;
            /** Created At */
            created_at: string;
            /** Run Id */
            run_id: string;
            /** Seal Notes */
            seal_notes?: string[] | null;
            /** Size Bytes */
            size_bytes: number;
        };
        /** CapsuleDeleted */
        CapsuleDeleted: {
            /** Audit */
            audit: {
                [key: string]: unknown;
            };
            /**
             * Not Erased
             * @description Present when a store may still hold rows of the run: its names.
             */
            not_erased?: string[] | null;
            /** Ok */
            ok: boolean;
            /**
             * Residue
             * @description Present when files were left on disk: the directory's name.
             */
            residue?: string | null;
            /** Run Id */
            run_id: string;
        };
        /**
         * CapsuleDetail
         * @description A single run capsule, with the manifest fields the list view omits.
         */
        CapsuleDetail: {
            /** Capture Mode */
            capture_mode?: string | null;
            /** Command */
            command?: string[] | null;
            /** Created At */
            created_at?: string | null;
            /** Duration Ms */
            duration_ms?: number | null;
            /** Exit Code */
            exit_code?: number | null;
            /**
             * Findings
             * @description Present with seal_invalid: why the capsule's seal does not verify.
             */
            findings?: components["schemas"]["CapsuleFinding"][] | null;
            /** Finished At */
            finished_at?: string | null;
            /** Model Call Count */
            model_call_count?: number | null;
            /** Mutating Tool Count */
            mutating_tool_count?: number | null;
            /** Novafabric Version */
            novafabric_version?: string | null;
            /** Run Id */
            run_id: string;
            /** Schema Version */
            schema_version?: string | null;
            /**
             * Seal Invalid
             * @description Present (true) when the capsule has a seal that does not verify. Absent for a seal that verifies and for a capsule with no seal. With the S3 capsule store such a capsule is refused at upload and read, and the list does not check seals.
             */
            seal_invalid?: boolean | null;
            /**
             * Status
             * @description Run outcome; 'unknown' when the manifest does not record one.
             */
            status: string;
            /** Tool Call Count */
            tool_call_count?: number | null;
        };
        /**
         * CapsuleFinding
         * @description A problem the server found while reading a capsule.
         */
        CapsuleFinding: {
            /**
             * Code
             * @description Machine-readable code, such as ``seal_invalid``.
             */
            code: string;
            /** Message */
            message: string;
        };
        /**
         * CapsuleListResponse
         * @description ``GET /v0/capsules``.
         */
        CapsuleListResponse: {
            /** Items */
            items: components["schemas"]["CapsuleSummary"][];
            /**
             * Next Cursor
             * @description Opaque cursor for the next page; null when no more pages.
             */
            next_cursor?: string | null;
            /**
             * Total
             * @description Total count of matching items, without pagination applied. Present on the first page only; keyset pages omit it by design.
             */
            total?: number | null;
        };
        /**
         * CapsuleSummary
         * @description One run capsule as returned by the list endpoint.
         */
        CapsuleSummary: {
            /** Command */
            command?: string[] | null;
            /** Created At */
            created_at?: string | null;
            /** Duration Ms */
            duration_ms?: number | null;
            /** Exit Code */
            exit_code?: number | null;
            /** Finished At */
            finished_at?: string | null;
            /** Run Id */
            run_id: string;
            /**
             * Seal Invalid
             * @description Present (true) when the capsule has a seal that does not verify. Absent for a seal that verifies and for a capsule with no seal. With the S3 capsule store such a capsule is refused at upload and read, and the list does not check seals.
             */
            seal_invalid?: boolean | null;
            /**
             * Status
             * @description Run outcome; 'unknown' when the manifest does not record one.
             */
            status: string;
        };
        /** CreateApiKeyRequest */
        CreateApiKeyRequest: {
            /** Expires In Days */
            expires_in_days?: number | null;
            /** Owner */
            owner: string;
            /** Roles */
            roles?: string[];
            /** Workspace */
            workspace?: string | null;
        };
        /** CreateOrgRequest */
        CreateOrgRequest: {
            /** Name */
            name: string;
            /** Slug */
            slug: string;
        };
        /** CreateServiceAccountRequest */
        CreateServiceAccountRequest: {
            /**
             * Description
             * @default
             */
            description: string;
            /**
             * Expires In Days
             * @default 90
             */
            expires_in_days: number;
            /** Name */
            name: string;
        };
        /** CreateWebhookRequest */
        CreateWebhookRequest: {
            /**
             * Description
             * @default
             */
            description: string;
            /**
             * Disabled
             * @default false
             */
            disabled: boolean;
            /** Event Types */
            event_types?: string[] | null;
            /** Url */
            url: string;
            /** Workspace */
            workspace?: string | null;
        };
        /** CreateWorkspaceRequest */
        CreateWorkspaceRequest: {
            /** Name */
            name: string;
            /** Org Id */
            org_id: string;
            /** Slug */
            slug: string;
        };
        /** DeletedById */
        DeletedById: {
            /** Id */
            id: string;
            /** Ok */
            ok: boolean;
        };
        /**
         * DetailError
         * @description An error the web framework answers, which does not use the error envelope.
         */
        DetailError: {
            /** Detail */
            detail: string;
        };
        /**
         * ErrorDetail
         * @description The inner object of the standard error envelope.
         */
        ErrorDetail: {
            /**
             * Code
             * @example not_found
             */
            code: string;
            /**
             * Details
             * @description Structured, machine-readable context for the error.
             */
            details?: {
                [key: string]: unknown;
            };
            /**
             * Message
             * @example Asset 'my-agent@v1.0' not found.
             */
            message: string;
        };
        /**
         * ErrorEnvelope
         * @description Every non-2xx response body: ``{"error": {"code", "message", "details"}}``.
         */
        ErrorEnvelope: {
            error: components["schemas"]["ErrorDetail"];
        };
        /** FlushJwksResponse */
        FlushJwksResponse: {
            /** Message */
            message: string;
            /** Ok */
            ok: boolean;
        };
        /** HTTPValidationError */
        HTTPValidationError: {
            /** Detail */
            detail?: components["schemas"]["ValidationError"][];
        };
        /** LineageNode */
        LineageNode: {
            /** Kind */
            kind: string;
            /** Node Id */
            node_id: string;
            /** Payload */
            payload: unknown;
            /** Ref */
            ref: string;
        };
        /** LineageNodeListResponse */
        LineageNodeListResponse: {
            /** Items */
            items: components["schemas"]["LineageNode"][];
            /**
             * Next Cursor
             * @description Opaque cursor for the next page; null when no more pages.
             */
            next_cursor?: string | null;
            /**
             * Total
             * @description Total count of matching items, without pagination applied. Present on the first page only; keyset pages omit it by design.
             */
            total?: number | null;
        };
        /** LineageWalkResponse */
        LineageWalkResponse: {
            /** Depth */
            depth: number;
            /** Kind */
            kind: string | null;
            /**
             * Known
             * @description Whether the graph holds what was asked for: false when it does not, null for a caller limited to a workspace when the answer is empty.
             */
            known: boolean | null;
            /** Nodes */
            nodes: components["schemas"]["LineageNode"][];
            /**
             * Nodes Truncated
             * @description More nodes exist past the row limit, which a greater depth cannot help.
             */
            nodes_truncated: boolean;
            /** Ref */
            ref: string;
            /**
             * Truncated
             * @description More nodes exist past the depth or the row limit.
             */
            truncated: boolean;
        };
        /** ListedApiKey */
        ListedApiKey: {
            /** Created At */
            created_at: string;
            /** Expires At */
            expires_at: string | null;
            /** Key Id */
            key_id: string;
            /** Last Used At */
            last_used_at: string | null;
            /** Owner */
            owner: string;
            /** Revoked At */
            revoked_at: string | null;
            /** Roles */
            roles: string[];
            /** Rotate Expires At */
            rotate_expires_at: string | null;
            /** Rotated To */
            rotated_to: string | null;
            /**
             * Status
             * @enum {string}
             */
            status: "active" | "revoked" | "expired";
            /** Workspace */
            workspace: string | null;
        };
        /** Membership */
        Membership: {
            /** Created At */
            created_at: string;
            /** Created By */
            created_by: string;
            /** Principal */
            principal: string;
            /** Role */
            role: string;
            /** Scope Id */
            scope_id: string;
            /** Scope Type */
            scope_type: string;
        };
        /** MembershipGranted */
        MembershipGranted: {
            /**
             * Created
             * @description False when the principal already had the role.
             */
            created: boolean;
            /** Ok */
            ok: boolean;
            /** Principal */
            principal: string;
            /** Role */
            role: string;
            /** Scope Id */
            scope_id: string;
            /** Scope Type */
            scope_type: string;
        };
        /** MembershipRequest */
        MembershipRequest: {
            /** Principal */
            principal: string;
            /** Role */
            role: string;
        };
        /** MembershipRevoked */
        MembershipRevoked: {
            /** Ok */
            ok: boolean;
            /** Principal */
            principal: string;
            /** Role */
            role: string;
            /** Scope Id */
            scope_id: string;
        };
        /** OrgListResponse */
        OrgListResponse: {
            /** Orgs */
            orgs: components["schemas"]["Organization"][];
            /**
             * Truncated
             * @description True when there are more rows than the 10,000 this route returns.
             */
            truncated: boolean;
        };
        /** OrgResponse */
        OrgResponse: {
            org: components["schemas"]["Organization"];
        };
        /** OrgUsage */
        OrgUsage: {
            /** Metrics */
            metrics: {
                [key: string]: number;
            };
            /** Org */
            org: string;
        };
        /** Organization */
        Organization: {
            /** Created At */
            created_at: string;
            /** Created By */
            created_by: string;
            /** Id */
            id: string;
            /** Name */
            name: string;
            /** Slug */
            slug: string;
        };
        /** PolicyResponse */
        PolicyResponse: {
            /** Created At */
            created_at: string;
            /** Predicate */
            predicate: {
                [key: string]: unknown;
            };
            /** Version */
            version: number;
        };
        /** ProposalSummary */
        ProposalSummary: {
            /** Approval Timestamp */
            approval_timestamp?: string | null;
            /** Approver Subject */
            approver_subject?: string | null;
            /** Capsule Id */
            capsule_id: string;
            /** Decision */
            decision?: string | null;
            /** Has Approval */
            has_approval: boolean;
            /** Justification */
            justification: string;
            /** Policy Version */
            policy_version: string;
            /** Proposer Subject */
            proposer_subject: string;
            /** Timestamp */
            timestamp: string;
            /** Uuid */
            uuid: string;
        };
        /** RegistrationSuggestion */
        RegistrationSuggestion: {
            /** Asset Type */
            asset_type: string;
            /** Call Count */
            call_count: number;
            /** Confidence */
            confidence: number;
            /** Detected Name */
            detected_name: string;
            /** Detected Version */
            detected_version: string;
            /** Draft Spec Yaml */
            draft_spec_yaml: string;
            /** Warnings */
            warnings: string[];
        };
        /** ReplayChainResponse */
        ReplayChainResponse: {
            /** Chain */
            chain: components["schemas"]["LineageNode"][];
            /**
             * Known
             * @description Whether the graph holds what was asked for: false when it does not, null for a caller limited to a workspace when the answer is empty.
             */
            known: boolean | null;
            /** Run Id */
            run_id: string;
            /** Truncated */
            truncated: boolean;
        };
        /** ReplayJob */
        ReplayJob: {
            /** Created At */
            created_at: string;
            /** Error */
            error: string | null;
            /** Finished At */
            finished_at: string | null;
            /** Mode */
            mode: string;
            /** Replay Id */
            replay_id: string;
            /** Run Id */
            run_id: string;
            /**
             * Status
             * @enum {string}
             */
            status: "pending" | "running" | "completed" | "failed" | "cancelled";
        };
        /** RevokeOfflineTokenRequest */
        RevokeOfflineTokenRequest: {
            /** Reason */
            reason?: string | null;
        };
        /** RevokedOfflineToken */
        RevokedOfflineToken: {
            /** Already Revoked */
            already_revoked: boolean;
            /** Ok */
            ok: boolean;
            /** Revoked */
            revoked: boolean;
            /** Revoked At */
            revoked_at: string;
            /** Token Id */
            token_id: string;
        };
        /**
         * Role
         * @enum {string}
         */
        Role: "reader" | "writer" | "admin" | "auditor";
        /** RoleAssigned */
        RoleAssigned: {
            /** Assigned By */
            assigned_by: string;
            /** Ok */
            ok: boolean;
            /** Role */
            role: string;
            /** Subject */
            subject: string;
        };
        /** RoleAssignment */
        RoleAssignment: {
            /** Assigned At */
            assigned_at: string;
            /** Assigned By */
            assigned_by: string;
            /**
             * Effective Now
             * @description False while stored assignments are not in force.
             */
            effective_now: boolean;
            /** Role */
            role: string;
            /** Subject */
            subject: string;
        };
        /** RoleListResponse */
        RoleListResponse: {
            /**
             * Message
             * @description Why assignments are not in force; empty when they are.
             */
            message: string;
            /** Roles */
            roles: components["schemas"]["RoleAssignment"][];
            /** Server Mode */
            server_mode: boolean;
            /**
             * Truncated
             * @description True when there are more rows than the 10,000 this route returns.
             */
            truncated: boolean;
        };
        /** RoleRevoked */
        RoleRevoked: {
            /** Ok */
            ok: boolean;
            /** Role */
            role: string;
            /** Subject */
            subject: string;
        };
        /** RotatedApiKeyRecord */
        RotatedApiKeyRecord: {
            /** Created At */
            created_at: string;
            /** Expires At */
            expires_at: string | null;
            /** Key Id */
            key_id: string;
            /** Owner */
            owner: string;
            /** Revoked At */
            revoked_at: string | null;
            /** Roles */
            roles: string[];
            /** Rotate Expires At */
            rotate_expires_at: string;
            /** Rotate Overlap Seconds */
            rotate_overlap_seconds: number;
            /** Workspace */
            workspace: string | null;
        };
        /** ScimAttribute */
        ScimAttribute: {
            /** Multivalued */
            multiValued?: boolean | null;
            /** Name */
            name: string;
            /** Required */
            required: boolean;
            /** Type */
            type: string;
            /** Uniqueness */
            uniqueness?: string | null;
        };
        /** ScimAuthenticationScheme */
        ScimAuthenticationScheme: {
            /** Description */
            description: string;
            /** Name */
            name: string;
            /** Type */
            type: string;
        };
        /** ScimBulk */
        ScimBulk: {
            /** Maxoperations */
            maxOperations: number;
            /** Maxpayloadsize */
            maxPayloadSize: number;
            /** Supported */
            supported: boolean;
        };
        /** ScimEmail */
        ScimEmail: {
            /** Primary */
            primary?: boolean | null;
            /** Value */
            value?: string | null;
        };
        /**
         * ScimErrorBody
         * @description The SCIM error body (RFC 7644, section 3.12).
         */
        ScimErrorBody: {
            /** Detail */
            detail: string;
            /**
             * Schemas
             * @example [
             *       "urn:ietf:params:scim:api:messages:2.0:Error"
             *     ]
             */
            schemas: string[];
            /**
             * Scimtype
             * @description Present on 400, 404 and 409 answers.
             * @example invalidFilter
             * @example invalidPath
             * @example invalidSyntax
             * @example invalidValue
             * @example uniqueness
             */
            scimType?: string | null;
            /**
             * Status
             * @description The HTTP status code, as a string.
             * @example 404
             */
            status: string;
        };
        /** ScimFilter */
        ScimFilter: {
            /** Maxresults */
            maxResults: number;
            /** Supported */
            supported: boolean;
        };
        /**
         * ScimGroupList
         * @description One page of groups.
         */
        ScimGroupList: {
            /** Resources */
            Resources: components["schemas"]["ScimGroupResource"][];
            /**
             * Itemsperpage
             * @description The next page starts at `startIndex` plus this.
             */
            itemsPerPage: number;
            /** Schemas */
            schemas: string[];
            /** Startindex */
            startIndex: number;
            /**
             * Totalresults
             * @description All matches, not only those of this page.
             */
            totalResults: number;
        };
        /**
         * ScimGroupResource
         * @description A group, with all its members.
         */
        ScimGroupResource: {
            /** Displayname */
            displayName: string;
            /** Externalid */
            externalId?: string | null;
            /** Id */
            id: string;
            /** Members */
            members: components["schemas"]["ScimMember"][];
            meta: components["schemas"]["ScimMeta"];
            /** Schemas */
            schemas: string[];
        };
        /** ScimLocation */
        ScimLocation: {
            /** Location */
            location: string;
            /** Resourcetype */
            resourceType: string;
        };
        /** ScimMember */
        ScimMember: {
            /**
             * Value
             * @description The `id` of a user.
             */
            value: string;
        };
        /** ScimMeta */
        ScimMeta: {
            /** Created */
            created: string;
            /** Lastmodified */
            lastModified: string;
            /** Location */
            location: string;
            /** Resourcetype */
            resourceType: string;
        };
        /** ScimResourceType */
        ScimResourceType: {
            /** Endpoint */
            endpoint: string;
            /** Id */
            id: string;
            meta: components["schemas"]["ScimLocation"];
            /** Name */
            name: string;
            /** Schema */
            schema: string;
            /** Schemas */
            schemas: string[];
        };
        /**
         * ScimResourceTypeList
         * @description ``GET /scim/v2/ResourceTypes``.
         */
        ScimResourceTypeList: {
            /** Resources */
            Resources: components["schemas"]["ScimResourceType"][];
            /**
             * Itemsperpage
             * @description The next page starts at `startIndex` plus this.
             */
            itemsPerPage: number;
            /** Schemas */
            schemas: string[];
            /** Startindex */
            startIndex: number;
            /**
             * Totalresults
             * @description All matches, not only those of this page.
             */
            totalResults: number;
        };
        /** ScimSchemaDefinition */
        ScimSchemaDefinition: {
            /** Attributes */
            attributes: components["schemas"]["ScimAttribute"][];
            /** Description */
            description: string;
            /** Id */
            id: string;
            meta: components["schemas"]["ScimLocation"];
            /** Name */
            name: string;
        };
        /**
         * ScimSchemaList
         * @description ``GET /scim/v2/Schemas``.
         */
        ScimSchemaList: {
            /** Resources */
            Resources: components["schemas"]["ScimSchemaDefinition"][];
            /**
             * Itemsperpage
             * @description The next page starts at `startIndex` plus this.
             */
            itemsPerPage: number;
            /** Schemas */
            schemas: string[];
            /** Startindex */
            startIndex: number;
            /**
             * Totalresults
             * @description All matches, not only those of this page.
             */
            totalResults: number;
        };
        /**
         * ScimServiceProviderConfig
         * @description ``GET /scim/v2/ServiceProviderConfig``.
         */
        ScimServiceProviderConfig: {
            /** Authenticationschemes */
            authenticationSchemes: components["schemas"]["ScimAuthenticationScheme"][];
            bulk: components["schemas"]["ScimBulk"];
            changePassword: components["schemas"]["ScimSupported"];
            /** Documentationuri */
            documentationUri: string;
            etag: components["schemas"]["ScimSupported"];
            filter: components["schemas"]["ScimFilter"];
            meta: components["schemas"]["ScimLocation"];
            patch: components["schemas"]["ScimSupported"];
            /** Schemas */
            schemas: string[];
            sort: components["schemas"]["ScimSupported"];
        };
        /** ScimSupported */
        ScimSupported: {
            /** Supported */
            supported: boolean;
        };
        /**
         * ScimUserList
         * @description One page of users.
         */
        ScimUserList: {
            /** Resources */
            Resources: components["schemas"]["ScimUserResource"][];
            /**
             * Itemsperpage
             * @description The next page starts at `startIndex` plus this.
             */
            itemsPerPage: number;
            /** Schemas */
            schemas: string[];
            /** Startindex */
            startIndex: number;
            /**
             * Totalresults
             * @description All matches, not only those of this page.
             */
            totalResults: number;
        };
        /**
         * ScimUserResource
         * @description A user. An attribute that was never set is absent.
         */
        ScimUserResource: {
            /** Active */
            active: boolean;
            /** Displayname */
            displayName?: string | null;
            /** Emails */
            emails?: components["schemas"]["ScimEmail"][] | null;
            /** Externalid */
            externalId?: string | null;
            /** Id */
            id: string;
            meta: components["schemas"]["ScimMeta"];
            /** Schemas */
            schemas: string[];
            /** Username */
            userName: string;
        };
        /**
         * ScoreSubmissionResult
         * @description ``POST /v0/capsules/{run_id}/scores``.
         *
         *     Returned for **both** 201 (appended) and 200 (idempotent replay). The
         *     previous published contract declared the 200 as bodiless; the route returns
         *     the same body either way and only the status code differs.
         */
        ScoreSubmissionResult: {
            /** Config Bound */
            config_bound: boolean;
            /** Idempotent Replay */
            idempotent_replay: boolean;
            /**
             * Score
             * @description The stored score record.
             */
            score: {
                [key: string]: unknown;
            };
            /**
             * Submission
             * @description Who submitted, as distinct from what evaluator produced the value: principal, scope and received_at.
             */
            submission?: {
                [key: string]: unknown;
            };
        };
        /** ServiceAccount */
        ServiceAccount: {
            /** Created At */
            created_at: string;
            /** Created By */
            created_by: string;
            /** Description */
            description: string;
            /**
             * Disabled
             * @description 1 when disabled, else 0.
             */
            disabled: number;
            /** Id */
            id: string;
            /** Name */
            name: string;
            /** Token Jti */
            token_jti: string | null;
        };
        /** ServiceAccountCreated */
        ServiceAccountCreated: {
            /** Note */
            note: string;
            service_account: components["schemas"]["ServiceAccount"];
            /** Subject */
            subject: string;
            /**
             * Token
             * @description The offline token. Shown once, never stored.
             */
            token: string;
            /** Token Id */
            token_id: string;
        };
        /** ServiceAccountDisabled */
        ServiceAccountDisabled: {
            /** Disabled */
            disabled: boolean;
            /** Id */
            id: string;
            /** Ok */
            ok: boolean;
            /** Token Revoked */
            token_revoked: boolean;
        };
        /** ServiceAccountListResponse */
        ServiceAccountListResponse: {
            /** Service Accounts */
            service_accounts: components["schemas"]["ServiceAccount"][];
            /**
             * Truncated
             * @description True when there are more rows than the 10,000 this route returns.
             */
            truncated: boolean;
        };
        /** StepUpDetail */
        StepUpDetail: {
            /** Action */
            action: string;
            /**
             * Code
             * @constant
             */
            code: "step_up_required";
            /** Max Age Seconds */
            max_age_seconds: number;
            /** Message */
            message: string;
        };
        /**
         * StepUpError
         * @description 401 of a destructive route when the sign-in is older than the step-up limit.
         */
        StepUpError: {
            detail: components["schemas"]["StepUpDetail"];
        };
        /** SuggestionsResponse */
        SuggestionsResponse: {
            /** Suggestions */
            suggestions: components["schemas"]["RegistrationSuggestion"][];
            /** Total Capsules Analyzed */
            total_capsules_analyzed: number;
        };
        /** UpdateWebhookRequest */
        UpdateWebhookRequest: {
            /** Description */
            description?: string | null;
            /** Disabled */
            disabled?: boolean | null;
            /** Event Types */
            event_types?: string[] | null;
            /** Secret */
            secret?: string | null;
            /** Url */
            url?: string | null;
            /** Workspace */
            workspace?: string | null;
        };
        /**
         * UsageResponse
         * @description ``GET /v0/usage``. ``global`` and ``drift`` are answered to an admin or auditor only.
         */
        UsageResponse: {
            /** Drift */
            drift?: {
                [key: string]: unknown;
            } | null;
            /** Global */
            global?: {
                [key: string]: unknown;
            } | null;
            /** Next Cursor */
            next_cursor: string | null;
            /** Orgs */
            orgs: components["schemas"]["OrgUsage"][];
            /** Period */
            period: string;
            /** Workspaces */
            workspaces: components["schemas"]["WorkspaceUsage"][];
        };
        /** ValidationError */
        ValidationError: {
            /** Context */
            ctx?: Record<string, never>;
            /** Input */
            input?: unknown;
            /** Location */
            loc: (string | number)[];
            /** Message */
            msg: string;
            /** Error Type */
            type: string;
        };
        /** VerifyResponse */
        VerifyResponse: {
            /** Capsule Id */
            capsule_id: string;
            /** Check Results */
            check_results: {
                [key: string]: unknown;
            }[];
            /**
             * Content Checked
             * @default false
             */
            content_checked: boolean;
            /** Exit Code */
            exit_code: number;
            /** Message */
            message: string;
            /** Passed */
            passed: boolean;
            /** Target Environment */
            target_environment?: string | null;
        };
        /** VersionResponse */
        VersionResponse: {
            /** Build Sha Source */
            build_sha_source: string;
            /** Extras */
            extras: string[];
            /** Features */
            features: {
                [key: string]: boolean;
            };
            /** Git Sha */
            git_sha: string;
            /** Schema Revision */
            schema_revision: string;
            /** Version */
            version: string;
        };
        /** Webhook */
        Webhook: {
            /** Created At */
            created_at: string;
            /** Created By */
            created_by: string;
            /** Description */
            description: string;
            /** Disabled */
            disabled: boolean;
            /** Event Types */
            event_types: string[] | null;
            /** Hook Id */
            hook_id: string;
            /**
             * Secret At Rest
             * @enum {string}
             */
            secret_at_rest: "wrapped" | "plaintext";
            /** Updated At */
            updated_at: string;
            /**
             * Url
             * @description The target, with every part that can carry a token masked.
             */
            url: string;
            /** Workspace */
            workspace: string | null;
        };
        /** WebhookCreated */
        WebhookCreated: {
            /** Note */
            note: string;
            /**
             * Secret
             * @description The signing secret. Shown once.
             */
            secret: string;
            webhook: components["schemas"]["Webhook"];
        };
        /** WebhookDeleted */
        WebhookDeleted: {
            /** Deleted */
            deleted: boolean;
            /** Hook Id */
            hook_id: string;
            /** Ok */
            ok: boolean;
        };
        /** WebhookDelivery */
        WebhookDelivery: {
            /** Attempts */
            attempts: number;
            /** Created At */
            created_at: string;
            /** Delivery Id */
            delivery_id: string;
            /** Event Id */
            event_id: string;
            /** Event Type */
            event_type: string;
            /** Hook Id */
            hook_id: string;
            /** Last Error */
            last_error: string | null;
            /** Last Status Code */
            last_status_code: number | null;
            /** Next Attempt At */
            next_attempt_at: string | null;
            /** Payload */
            payload: string;
            /** Redelivery Of */
            redelivery_of: string | null;
            /**
             * Status
             * @enum {string}
             */
            status: "pending" | "retrying" | "delivered" | "failed" | "dropped";
            /** Updated At */
            updated_at: string;
        };
        /** WebhookDeliveryListResponse */
        WebhookDeliveryListResponse: {
            /** Deliveries */
            deliveries: components["schemas"]["WebhookDelivery"][];
            /** Next Cursor */
            next_cursor: string | null;
            /** Total */
            total: number;
        };
        /** WebhookListResponse */
        WebhookListResponse: {
            /**
             * Total
             * @description The number of subscriptions in this answer.
             */
            total: number;
            /**
             * Truncated
             * @description True when there are more rows than the 10,000 this route returns.
             */
            truncated: boolean;
            /** Webhooks */
            webhooks: components["schemas"]["Webhook"][];
        };
        /** WebhookPinged */
        WebhookPinged: {
            /** Delivery Id */
            delivery_id: string;
        };
        /** WebhookRedelivered */
        WebhookRedelivered: {
            /** Delivery Id */
            delivery_id: string;
            /** Ok */
            ok: boolean;
            /** Redelivery */
            redelivery: boolean;
        };
        /** WebhookResponse */
        WebhookResponse: {
            webhook: components["schemas"]["Webhook"];
        };
        /** Workspace */
        Workspace: {
            /** Created At */
            created_at: string;
            /** Created By */
            created_by: string;
            /** Id */
            id: string;
            /** Name */
            name: string;
            /** Org Id */
            org_id: string;
            /** Slug */
            slug: string;
        };
        /** WorkspaceCreated */
        WorkspaceCreated: {
            workspace: components["schemas"]["Workspace"];
        };
        /** WorkspaceListResponse */
        WorkspaceListResponse: {
            /**
             * Truncated
             * @description True when there are more rows than the 10,000 this route returns.
             */
            truncated: boolean;
            /** Workspaces */
            workspaces: components["schemas"]["Workspace"][];
        };
        /** WorkspaceResponse */
        WorkspaceResponse: {
            /** Memberships */
            memberships: components["schemas"]["Membership"][];
            /**
             * Memberships Truncated
             * @description True when there are more rows than the 10,000 this route returns.
             */
            memberships_truncated: boolean;
            workspace: components["schemas"]["Workspace"];
        };
        /** WorkspaceUsage */
        WorkspaceUsage: {
            /** Metrics */
            metrics: {
                [key: string]: number;
            };
            /** Org */
            org: string;
            /**
             * Quota
             * @description Present for a workspace with a configured budget.
             */
            quota?: {
                [key: string]: unknown;
            } | null;
            /** Workspace */
            workspace: string;
        };
    };
    responses: {
        /** @description The stored capsule failed its integrity check and is not served (`capsule_integrity_failed`). */
        CapsuleIntegrity: {
            headers: {
                [name: string]: unknown;
            };
            content: {
                "application/json": components["schemas"]["ErrorEnvelope"];
            };
        };
        /** @description Authenticated but not permitted: a missing role, or a workspace-bound API key used outside its workspace. */
        Forbidden: {
            headers: {
                [name: string]: unknown;
            };
            content: {
                "application/json": components["schemas"]["ErrorEnvelope"];
            };
        };
        /** @description Invalid request parameters or body. A body that cannot be decoded at all is answered with `detail` instead of the error envelope. */
        MalformedBody: {
            headers: {
                [name: string]: unknown;
            };
            content: {
                "application/json": components["schemas"]["ErrorEnvelope"] | components["schemas"]["DetailError"];
            };
        };
        /** @description Not supported when capsules are kept in an object store (`unsupported_with_object_store`). */
        NotWithObjectStore: {
            headers: {
                [name: string]: unknown;
            };
            content: {
                "application/json": components["schemas"]["ErrorEnvelope"];
            };
        };
        /** @description The request body, or a capsule file the route reads, exceeds a size limit. */
        PayloadTooLarge: {
            headers: {
                [name: string]: unknown;
            };
            content: {
                "application/json": components["schemas"]["ErrorEnvelope"];
            };
        };
        /** @description SCIM is not enabled on this server. */
        ScimDisabled: {
            headers: {
                [name: string]: unknown;
            };
            content: {
                "application/json": components["schemas"]["DetailError"];
            };
        };
        /** @description Missing or invalid provisioning token. */
        ScimUnauthenticated: {
            headers: {
                /** @description A `Bearer` challenge (RFC 9110, section 11.6.1), with `error` when a credential was sent and refused. */
                "WWW-Authenticate"?: string;
                [name: string]: unknown;
            };
            content: {
                "application/scim+json": components["schemas"]["ScimErrorBody"];
            };
        };
        /** @description `rate_limited`, with `Retry-After` and the `X-RateLimit-*` headers, when rate limiting is on; or `quota_exceeded`, without them, when a hard storage quota is reached. */
        TooManyRequests: {
            headers: {
                /** @description Seconds to wait before a retry. */
                "Retry-After"?: number;
                /** @description The most requests one burst may hold. */
                "X-RateLimit-Limit"?: number;
                /** @description Requests left in the current burst. */
                "X-RateLimit-Remaining"?: number;
                /** @description Seconds until the burst is full again. */
                "X-RateLimit-Reset"?: number;
                [name: string]: unknown;
            };
            content: {
                "application/json": components["schemas"]["ErrorEnvelope"];
            };
        };
        /** @description Missing or invalid bearer token. */
        Unauthenticated: {
            headers: {
                /** @description A `Bearer` challenge (RFC 9110, section 11.6.1), with `error` when a credential was sent and refused. */
                "WWW-Authenticate"?: string;
                [name: string]: unknown;
            };
            content: {
                "application/json": components["schemas"]["ErrorEnvelope"];
            };
        };
        /** @description Missing or invalid bearer token; or, with step-up authentication on, a sign-in older than its limit (`detail.code` is `step_up_required`). */
        UnauthenticatedOrStale: {
            headers: {
                /** @description A `Bearer` challenge (RFC 9110, section 11.6.1), with `error` when a credential was sent and refused. */
                "WWW-Authenticate"?: string;
                [name: string]: unknown;
            };
            content: {
                "application/json": components["schemas"]["ErrorEnvelope"] | components["schemas"]["StepUpError"];
            };
        };
        /** @description The server cannot answer now: it is busy, the registry or the capsule store did not answer or cannot be written, or the audit log cannot take the record of the call (`audit_unavailable`, nothing was done); or a new credential's record was lost, and it was withdrawn (`credential_withdrawn`) or is still live (`credential_not_withdrawn`, named in `details`). `Retry-After` is present when the server knows how long to wait. */
        Unavailable: {
            headers: {
                /** @description Seconds to wait before a retry. */
                "Retry-After"?: number;
                /** @description `busy` when the request was refused before any of it was handled, so sending it again is safe. */
                "X-Nova-Admission"?: string;
                [name: string]: unknown;
            };
            content: {
                "application/json": components["schemas"]["ErrorEnvelope"];
            };
        };
    };
    parameters: {
        /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
        "X-NovaFabric-Workspace": string;
    };
    requestBodies: never;
    headers: never;
    pathItems: never;
}
export type $defs = Record<string, never>;
export interface operations {
    mcp_server_card__well_known_mcp_json_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    health_health_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    list_groups_scim_v2_Groups_get: {
        parameters: {
            query?: {
                /** @description `<attribute> eq <value>`, on displayName, externalId. */
                filter?: string;
                /** @description The first resource of the page, from 1. */
                startIndex?: number;
                /** @description The most resources to answer; at most, and by default, 200. */
                count?: number;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/scim+json": components["schemas"]["ScimGroupList"];
                };
            };
            /** @description The body, the filter or the page is not valid SCIM. */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/scim+json": components["schemas"]["ScimErrorBody"];
                };
            };
            401: components["responses"]["ScimUnauthenticated"];
            404: components["responses"]["ScimDisabled"];
            429: components["responses"]["TooManyRequests"];
        };
    };
    create_group_scim_v2_Groups_post: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /** Displayname */
                    displayName: string;
                    /** Externalid */
                    externalId?: string | null;
                    /** Members */
                    members?: {
                        /**
                         * Value
                         * @description The `id` of a user.
                         */
                        value: string;
                    }[] | null;
                    /**
                     * Schemas
                     * @description Must contain `urn:ietf:params:scim:schemas:core:2.0:Group`.
                     */
                    schemas: string[];
                } & {
                    [key: string]: unknown;
                };
                "application/scim+json": {
                    /** Displayname */
                    displayName: string;
                    /** Externalid */
                    externalId?: string | null;
                    /** Members */
                    members?: {
                        /**
                         * Value
                         * @description The `id` of a user.
                         */
                        value: string;
                    }[] | null;
                    /**
                     * Schemas
                     * @description Must contain `urn:ietf:params:scim:schemas:core:2.0:Group`.
                     */
                    schemas: string[];
                } & {
                    [key: string]: unknown;
                };
            };
        };
        responses: {
            /** @description Never answered: a created resource is the 201. */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/scim+json": unknown;
                };
            };
            /** @description Created */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/scim+json": components["schemas"]["ScimGroupResource"];
                };
            };
            /** @description The body, the filter or the page is not valid SCIM. */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/scim+json": components["schemas"]["ScimErrorBody"];
                };
            };
            401: components["responses"]["ScimUnauthenticated"];
            404: components["responses"]["ScimDisabled"];
            /** @description The `userName` is taken (`uniqueness`), or the change would remove the last admin (`mutability`). */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/scim+json": components["schemas"]["ScimErrorBody"];
                };
            };
            /** @description The request body is too large, or the group would have more members than one group holds. */
            413: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                    "application/scim+json": components["schemas"]["ScimErrorBody"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    get_group_scim_v2_Groups__group_id__get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                group_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/scim+json": components["schemas"]["ScimGroupResource"];
                };
            };
            401: components["responses"]["ScimUnauthenticated"];
            /** @description No such user or group. Or: SCIM is not enabled on this server. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DetailError"];
                    "application/scim+json": components["schemas"]["ScimErrorBody"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            429: components["responses"]["TooManyRequests"];
        };
    };
    put_group_scim_v2_Groups__group_id__put: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                group_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /** Displayname */
                    displayName: string;
                    /** Externalid */
                    externalId?: string | null;
                    /** Members */
                    members?: {
                        /**
                         * Value
                         * @description The `id` of a user.
                         */
                        value: string;
                    }[] | null;
                    /**
                     * Schemas
                     * @description Must contain `urn:ietf:params:scim:schemas:core:2.0:Group`.
                     */
                    schemas: string[];
                } & {
                    [key: string]: unknown;
                };
                "application/scim+json": {
                    /** Displayname */
                    displayName: string;
                    /** Externalid */
                    externalId?: string | null;
                    /** Members */
                    members?: {
                        /**
                         * Value
                         * @description The `id` of a user.
                         */
                        value: string;
                    }[] | null;
                    /**
                     * Schemas
                     * @description Must contain `urn:ietf:params:scim:schemas:core:2.0:Group`.
                     */
                    schemas: string[];
                } & {
                    [key: string]: unknown;
                };
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/scim+json": components["schemas"]["ScimGroupResource"];
                };
            };
            /** @description The body, the filter or the page is not valid SCIM. */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/scim+json": components["schemas"]["ScimErrorBody"];
                };
            };
            401: components["responses"]["ScimUnauthenticated"];
            /** @description No such user or group. Or: SCIM is not enabled on this server. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DetailError"];
                    "application/scim+json": components["schemas"]["ScimErrorBody"];
                };
            };
            /** @description The `userName` is taken (`uniqueness`), or the change would remove the last admin (`mutability`). */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/scim+json": components["schemas"]["ScimErrorBody"];
                };
            };
            /** @description The request body is too large, or the group would have more members than one group holds. */
            413: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                    "application/scim+json": components["schemas"]["ScimErrorBody"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    delete_group_scim_v2_Groups__group_id__delete: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                group_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            204: {
                headers: {
                    [name: string]: unknown;
                };
                content?: never;
            };
            401: components["responses"]["ScimUnauthenticated"];
            /** @description No such user or group. Or: SCIM is not enabled on this server. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DetailError"];
                    "application/scim+json": components["schemas"]["ScimErrorBody"];
                };
            };
            /** @description The `userName` is taken (`uniqueness`), or the change would remove the last admin (`mutability`). */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/scim+json": components["schemas"]["ScimErrorBody"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            429: components["responses"]["TooManyRequests"];
        };
    };
    patch_group_scim_v2_Groups__group_id__patch: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                group_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /** Operations */
                    Operations: {
                        /**
                         * Op
                         * @description In any letter case.
                         * @enum {string}
                         */
                        op: "add" | "replace" | "remove";
                        /** Path */
                        path?: string | null;
                        /** Value */
                        value?: unknown;
                    }[];
                    /**
                     * Schemas
                     * @description Must contain `urn:ietf:params:scim:api:messages:2.0:PatchOp`.
                     */
                    schemas: string[];
                };
                "application/scim+json": {
                    /** Operations */
                    Operations: {
                        /**
                         * Op
                         * @description In any letter case.
                         * @enum {string}
                         */
                        op: "add" | "replace" | "remove";
                        /** Path */
                        path?: string | null;
                        /** Value */
                        value?: unknown;
                    }[];
                    /**
                     * Schemas
                     * @description Must contain `urn:ietf:params:scim:api:messages:2.0:PatchOp`.
                     */
                    schemas: string[];
                };
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/scim+json": components["schemas"]["ScimGroupResource"];
                };
            };
            /** @description The body, the filter or the page is not valid SCIM. */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/scim+json": components["schemas"]["ScimErrorBody"];
                };
            };
            401: components["responses"]["ScimUnauthenticated"];
            /** @description No such user or group. Or: SCIM is not enabled on this server. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DetailError"];
                    "application/scim+json": components["schemas"]["ScimErrorBody"];
                };
            };
            /** @description The `userName` is taken (`uniqueness`), or the change would remove the last admin (`mutability`). */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/scim+json": components["schemas"]["ScimErrorBody"];
                };
            };
            /** @description The request body is too large, or the group would have more members than one group holds. */
            413: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                    "application/scim+json": components["schemas"]["ScimErrorBody"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    resource_types_scim_v2_ResourceTypes_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/scim+json": components["schemas"]["ScimResourceTypeList"];
                };
            };
            401: components["responses"]["ScimUnauthenticated"];
            404: components["responses"]["ScimDisabled"];
            429: components["responses"]["TooManyRequests"];
        };
    };
    schemas_scim_v2_Schemas_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/scim+json": components["schemas"]["ScimSchemaList"];
                };
            };
            401: components["responses"]["ScimUnauthenticated"];
            404: components["responses"]["ScimDisabled"];
            429: components["responses"]["TooManyRequests"];
        };
    };
    service_provider_config_scim_v2_ServiceProviderConfig_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/scim+json": components["schemas"]["ScimServiceProviderConfig"];
                };
            };
            401: components["responses"]["ScimUnauthenticated"];
            404: components["responses"]["ScimDisabled"];
            429: components["responses"]["TooManyRequests"];
        };
    };
    list_users_scim_v2_Users_get: {
        parameters: {
            query?: {
                /** @description `<attribute> eq <value>`, on userName, externalId, active. */
                filter?: string;
                /** @description The first resource of the page, from 1. */
                startIndex?: number;
                /** @description The most resources to answer; at most, and by default, 200. */
                count?: number;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/scim+json": components["schemas"]["ScimUserList"];
                };
            };
            /** @description The body, the filter or the page is not valid SCIM. */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/scim+json": components["schemas"]["ScimErrorBody"];
                };
            };
            401: components["responses"]["ScimUnauthenticated"];
            404: components["responses"]["ScimDisabled"];
            /** @description The stored user cannot be read; the server log names it. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/scim+json": components["schemas"]["ScimErrorBody"];
                };
            };
            429: components["responses"]["TooManyRequests"];
        };
    };
    create_user_scim_v2_Users_post: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /**
                     * Active
                     * @default true
                     */
                    active?: boolean;
                    /** Displayname */
                    displayName?: string | null;
                    /** Emails */
                    emails?: {
                        /** Primary */
                        primary?: boolean | null;
                        /** Value */
                        value?: string | null;
                    }[] | null;
                    /** Externalid */
                    externalId?: string | null;
                    /**
                     * Schemas
                     * @description Must contain `urn:ietf:params:scim:schemas:core:2.0:User`.
                     */
                    schemas: string[];
                    /** Username */
                    userName: string;
                } & {
                    [key: string]: unknown;
                };
                "application/scim+json": {
                    /**
                     * Active
                     * @default true
                     */
                    active?: boolean;
                    /** Displayname */
                    displayName?: string | null;
                    /** Emails */
                    emails?: {
                        /** Primary */
                        primary?: boolean | null;
                        /** Value */
                        value?: string | null;
                    }[] | null;
                    /** Externalid */
                    externalId?: string | null;
                    /**
                     * Schemas
                     * @description Must contain `urn:ietf:params:scim:schemas:core:2.0:User`.
                     */
                    schemas: string[];
                    /** Username */
                    userName: string;
                } & {
                    [key: string]: unknown;
                };
            };
        };
        responses: {
            /** @description Never answered: a created resource is the 201. */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/scim+json": unknown;
                };
            };
            /** @description Created */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/scim+json": components["schemas"]["ScimUserResource"];
                };
            };
            /** @description The body, the filter or the page is not valid SCIM. */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/scim+json": components["schemas"]["ScimErrorBody"];
                };
            };
            401: components["responses"]["ScimUnauthenticated"];
            404: components["responses"]["ScimDisabled"];
            /** @description The `userName` is taken (`uniqueness`), or the change would remove the last admin (`mutability`). */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/scim+json": components["schemas"]["ScimErrorBody"];
                };
            };
            413: components["responses"]["PayloadTooLarge"];
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    get_user_scim_v2_Users__user_id__get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                user_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/scim+json": components["schemas"]["ScimUserResource"];
                };
            };
            401: components["responses"]["ScimUnauthenticated"];
            /** @description No such user or group. Or: SCIM is not enabled on this server. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DetailError"];
                    "application/scim+json": components["schemas"]["ScimErrorBody"];
                };
            };
            /** @description The stored user cannot be read; the server log names it. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/scim+json": components["schemas"]["ScimErrorBody"];
                };
            };
            429: components["responses"]["TooManyRequests"];
        };
    };
    put_user_scim_v2_Users__user_id__put: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                user_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /**
                     * Active
                     * @description Without it the user stays active or inactive, as it is.
                     */
                    active?: boolean;
                    /** Displayname */
                    displayName?: string | null;
                    /** Emails */
                    emails?: {
                        /** Primary */
                        primary?: boolean | null;
                        /** Value */
                        value?: string | null;
                    }[] | null;
                    /** Externalid */
                    externalId?: string | null;
                    /**
                     * Schemas
                     * @description Must contain `urn:ietf:params:scim:schemas:core:2.0:User`.
                     */
                    schemas: string[];
                    /** Username */
                    userName: string;
                } & {
                    [key: string]: unknown;
                };
                "application/scim+json": {
                    /**
                     * Active
                     * @description Without it the user stays active or inactive, as it is.
                     */
                    active?: boolean;
                    /** Displayname */
                    displayName?: string | null;
                    /** Emails */
                    emails?: {
                        /** Primary */
                        primary?: boolean | null;
                        /** Value */
                        value?: string | null;
                    }[] | null;
                    /** Externalid */
                    externalId?: string | null;
                    /**
                     * Schemas
                     * @description Must contain `urn:ietf:params:scim:schemas:core:2.0:User`.
                     */
                    schemas: string[];
                    /** Username */
                    userName: string;
                } & {
                    [key: string]: unknown;
                };
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/scim+json": components["schemas"]["ScimUserResource"];
                };
            };
            /** @description The body, the filter or the page is not valid SCIM. */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/scim+json": components["schemas"]["ScimErrorBody"];
                };
            };
            401: components["responses"]["ScimUnauthenticated"];
            /** @description No such user or group. Or: SCIM is not enabled on this server. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DetailError"];
                    "application/scim+json": components["schemas"]["ScimErrorBody"];
                };
            };
            /** @description The `userName` is taken (`uniqueness`), or the change would remove the last admin (`mutability`). */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/scim+json": components["schemas"]["ScimErrorBody"];
                };
            };
            413: components["responses"]["PayloadTooLarge"];
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    delete_user_scim_v2_Users__user_id__delete: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                user_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            204: {
                headers: {
                    [name: string]: unknown;
                };
                content?: never;
            };
            401: components["responses"]["ScimUnauthenticated"];
            /** @description No such user or group. Or: SCIM is not enabled on this server. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DetailError"];
                    "application/scim+json": components["schemas"]["ScimErrorBody"];
                };
            };
            /** @description The `userName` is taken (`uniqueness`), or the change would remove the last admin (`mutability`). */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/scim+json": components["schemas"]["ScimErrorBody"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            429: components["responses"]["TooManyRequests"];
        };
    };
    patch_user_scim_v2_Users__user_id__patch: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                user_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /** Operations */
                    Operations: {
                        /**
                         * Op
                         * @description In any letter case.
                         * @enum {string}
                         */
                        op: "add" | "replace" | "remove";
                        /** Path */
                        path?: string | null;
                        /** Value */
                        value?: unknown;
                    }[];
                    /**
                     * Schemas
                     * @description Must contain `urn:ietf:params:scim:api:messages:2.0:PatchOp`.
                     */
                    schemas: string[];
                };
                "application/scim+json": {
                    /** Operations */
                    Operations: {
                        /**
                         * Op
                         * @description In any letter case.
                         * @enum {string}
                         */
                        op: "add" | "replace" | "remove";
                        /** Path */
                        path?: string | null;
                        /** Value */
                        value?: unknown;
                    }[];
                    /**
                     * Schemas
                     * @description Must contain `urn:ietf:params:scim:api:messages:2.0:PatchOp`.
                     */
                    schemas: string[];
                };
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/scim+json": components["schemas"]["ScimUserResource"];
                };
            };
            /** @description The body, the filter or the page is not valid SCIM. */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/scim+json": components["schemas"]["ScimErrorBody"];
                };
            };
            401: components["responses"]["ScimUnauthenticated"];
            /** @description No such user or group. Or: SCIM is not enabled on this server. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DetailError"];
                    "application/scim+json": components["schemas"]["ScimErrorBody"];
                };
            };
            /** @description The `userName` is taken (`uniqueness`), or the change would remove the last admin (`mutability`). */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/scim+json": components["schemas"]["ScimErrorBody"];
                };
            };
            413: components["responses"]["PayloadTooLarge"];
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    flush_jwks_v0_admin_flush_jwks_post: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["FlushJwksResponse"];
                };
            };
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    revoke_offline_token_v0_admin_offline_tokens__token_id__revoke_post: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path: {
                token_id: string;
            };
            cookie?: never;
        };
        requestBody?: {
            content: {
                "application/json": components["schemas"]["RevokeOfflineTokenRequest"] | null;
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RevokedOfflineToken"];
                };
            };
            400: components["responses"]["MalformedBody"];
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            413: components["responses"]["PayloadTooLarge"];
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    list_roles_v0_admin_roles_get: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RoleListResponse"];
                };
            };
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    assign_role_v0_admin_roles_post: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["AssignRoleRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RoleAssigned"];
                };
            };
            400: components["responses"]["MalformedBody"];
            401: components["responses"]["UnauthenticatedOrStale"];
            403: components["responses"]["Forbidden"];
            413: components["responses"]["PayloadTooLarge"];
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    revoke_role_v0_admin_roles__subject___role__delete: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path: {
                subject: string;
                role: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RoleRevoked"];
                };
            };
            401: components["responses"]["UnauthenticatedOrStale"];
            403: components["responses"]["Forbidden"];
            /** @description The subject does not hold the role. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DetailError"];
                };
            };
            /** @description Revoking the role would leave no way to administer the server. */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DetailError"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    list_api_keys_v0_api_keys_get: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiKeyListResponse"];
                };
            };
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            /** @description The request does not match its schema (`detail`), or its content is refused. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"] | components["schemas"]["ErrorEnvelope"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    create_api_key_v0_api_keys_post: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["CreateApiKeyRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiKeyCreated"];
                };
            };
            /** @description Invalid request parameters or body. */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"] | components["schemas"]["DetailError"];
                };
            };
            401: components["responses"]["UnauthenticatedOrStale"];
            403: components["responses"]["Forbidden"];
            413: components["responses"]["PayloadTooLarge"];
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    revoke_api_key_v0_api_keys__key_id__delete: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path: {
                key_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiKeyRevoked"];
                };
            };
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            /** @description The requested resource does not exist. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    rotate_api_key_v0_api_keys__key_id__rotate_post: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path: {
                key_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiKeyRotated"];
                };
            };
            /** @description Invalid request parameters or body. */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            401: components["responses"]["UnauthenticatedOrStale"];
            403: components["responses"]["Forbidden"];
            /** @description The requested resource does not exist. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request does not match its schema (`detail`), or its content is refused. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"] | components["schemas"]["ErrorEnvelope"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    listAssets: {
        parameters: {
            query?: {
                limit?: number;
                cursor?: string | null;
                asset_type?: string | null;
                status?: string | null;
            };
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description A page of assets. `total` is present on the first page only — keyset pages omit it by design (ADR-0206). */
            200: {
                headers: {
                    /** @description `true` when the request used a legacy offset cursor (ADR-0188). */
                    Deprecation?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["AssetListResponse"];
                };
            };
            /** @description Invalid request parameters or body. */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description Missing or invalid bearer token. */
            401: {
                headers: {
                    /** @description A `Bearer` challenge (RFC 9110, section 11.6.1), with `error` when a credential was sent and refused. */
                    "WWW-Authenticate"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description Authenticated but not permitted (missing role). */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request does not match its schema (`detail`), or its content is refused. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"] | components["schemas"]["ErrorEnvelope"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    createAsset: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /**
                     * Spec Yaml
                     * @description The asset spec, as YAML text.
                     */
                    spec_yaml: string;
                } & {
                    [key: string]: unknown;
                };
            };
        };
        responses: {
            /** @description The registered asset. */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["AssetDetail"];
                };
            };
            /** @description Invalid request parameters or body. */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"] | components["schemas"]["DetailError"];
                };
            };
            /** @description Missing or invalid bearer token. */
            401: {
                headers: {
                    /** @description A `Bearer` challenge (RFC 9110, section 11.6.1), with `error` when a credential was sent and refused. */
                    "WWW-Authenticate"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description Authenticated but not permitted (missing role). */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request conflicts with the current state of the resource. */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            413: components["responses"]["PayloadTooLarge"];
            /** @description The request does not match its schema (`detail`), or its content is refused. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"] | components["schemas"]["ErrorEnvelope"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    getAsset: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path: {
                asset_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description The asset. */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["AssetDetail"];
                };
            };
            /** @description Missing or invalid bearer token. */
            401: {
                headers: {
                    /** @description A `Bearer` challenge (RFC 9110, section 11.6.1), with `error` when a credential was sent and refused. */
                    "WWW-Authenticate"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description Authenticated but not permitted (missing role). */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The requested resource does not exist. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request does not match its schema (`detail`), or its content is refused. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"] | components["schemas"]["ErrorEnvelope"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    promoteAsset: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path: {
                asset_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /**
                     * Force
                     * @description Promote although a gate refuses. A promotion to `production` still needs a policy that allows it.
                     * @default false
                     */
                    force?: boolean | null;
                    /**
                     * AssetStatus
                     * @enum {string}
                     */
                    to_status: "development" | "validated" | "pending_approval" | "staging" | "production" | "archived";
                } & {
                    [key: string]: unknown;
                };
            };
        };
        responses: {
            /** @description The promoted asset. */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["AssetDetail"];
                };
            };
            /** @description Invalid request parameters or body. */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"] | components["schemas"]["DetailError"];
                };
            };
            /** @description Missing or invalid bearer token. */
            401: {
                headers: {
                    /** @description A `Bearer` challenge (RFC 9110, section 11.6.1), with `error` when a credential was sent and refused. */
                    "WWW-Authenticate"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description Authenticated but not permitted (missing role). */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The requested resource does not exist. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request conflicts with the current state of the resource. */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description A precondition on the request was not met. */
            412: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            413: components["responses"]["PayloadTooLarge"];
            /** @description The request does not match its schema (`detail`), or its content is refused. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"] | components["schemas"]["ErrorEnvelope"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    assertion_consumer_service_v0_auth_saml_acs_post: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/x-www-form-urlencoded": {
                    /** @description The base64-encoded response. Other fields, `RelayState` among them, are ignored. */
                    SAMLResponse: string;
                };
            };
        };
        responses: {
            /** @description Not answered yet: this server cannot issue a session for a SAML sign-in, so a verified assertion is answered with 501. */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": unknown;
                };
            };
            /** @description Invalid request parameters or body. */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"] | components["schemas"]["DetailError"];
                };
            };
            /** @description The assertion was rejected. */
            401: {
                headers: {
                    /** @description A `Bearer` challenge (RFC 9110, section 11.6.1), with `error` when a credential was sent and refused. */
                    "WWW-Authenticate"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The requested resource does not exist. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            413: components["responses"]["PayloadTooLarge"];
            429: components["responses"]["TooManyRequests"];
            /** @description The operation failed on the server. */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description SAML sign-in is not enabled (`saml_not_available`), or the assertion verified but this server cannot issue a session for it yet (`saml_session_unavailable`). */
            501: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            503: components["responses"]["Unavailable"];
        };
    };
    sp_initiated_login_v0_auth_saml_login_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Never answered: a sign-in that starts is the 302. */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": unknown;
                };
            };
            /** @description To the identity provider's sign-in page. */
            302: {
                headers: {
                    Location?: string;
                    [name: string]: unknown;
                };
                content?: never;
            };
            /** @description The requested resource does not exist. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            /** @description Not supported by this server's configuration. */
            501: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
        };
    };
    sp_metadata_v0_auth_saml_metadata_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description The service-provider metadata. */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/samlmetadata+xml": string;
                };
            };
            /** @description The requested resource does not exist. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            429: components["responses"]["TooManyRequests"];
        };
    };
    listCapsules: {
        parameters: {
            query?: {
                limit?: number;
                cursor?: string | null;
            };
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description A page of run capsules. `total` is present on the first page only — keyset pages omit it by design (ADR-0206). */
            200: {
                headers: {
                    /** @description `true` when the request used a legacy offset cursor (ADR-0188). */
                    Deprecation?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["CapsuleListResponse"];
                };
            };
            /** @description Invalid request parameters or body. */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description Missing or invalid bearer token. */
            401: {
                headers: {
                    /** @description A `Bearer` challenge (RFC 9110, section 11.6.1), with `error` when a credential was sent and refused. */
                    "WWW-Authenticate"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description Authenticated but not permitted (missing role). */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request conflicts with the current state of the resource. */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request does not match its schema (`detail`), or its content is refused. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"] | components["schemas"]["ErrorEnvelope"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            500: components["responses"]["CapsuleIntegrity"];
            503: components["responses"]["Unavailable"];
        };
    };
    uploadCapsule: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "multipart/form-data": components["schemas"]["Body_uploadCapsule"];
            };
        };
        responses: {
            /** @description The stored capsule. */
            201: {
                headers: {
                    /** @description Present when a soft storage quota is exceeded: `<kind> <usage>/<limit>`. */
                    "X-NovaFabric-Quota-Warning"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["CapsuleSummary"];
                };
            };
            /** @description Invalid request parameters or body. */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"] | components["schemas"]["DetailError"];
                };
            };
            /** @description Missing or invalid bearer token. */
            401: {
                headers: {
                    /** @description A `Bearer` challenge (RFC 9110, section 11.6.1), with `error` when a credential was sent and refused. */
                    "WWW-Authenticate"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description Authenticated but not permitted (missing role). */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request conflicts with the current state of the resource. */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request body, or a capsule file the route reads, exceeds a size limit. */
            413: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request does not match its schema (`detail`), or its content is refused. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"] | components["schemas"]["ErrorEnvelope"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            500: components["responses"]["CapsuleIntegrity"];
            503: components["responses"]["Unavailable"];
            /** @description The server's storage is full; the request changed nothing. */
            507: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
        };
    };
    bulk_delete_capsules_v0_capsules_bulk_delete_post: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["BulkDeleteRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["BulkDeleteResponse"];
                };
            };
            /** @description Invalid request parameters or body. */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"] | components["schemas"]["DetailError"];
                };
            };
            401: components["responses"]["UnauthenticatedOrStale"];
            403: components["responses"]["Forbidden"];
            413: components["responses"]["PayloadTooLarge"];
            /** @description The request does not match its schema (`detail`), or its content is refused. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"] | components["schemas"]["ErrorEnvelope"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            501: components["responses"]["NotWithObjectStore"];
            503: components["responses"]["Unavailable"];
        };
    };
    getCapsule: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path: {
                run_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description The run capsule. */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["CapsuleDetail"];
                };
            };
            /** @description Invalid request parameters or body. */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description Missing or invalid bearer token. */
            401: {
                headers: {
                    /** @description A `Bearer` challenge (RFC 9110, section 11.6.1), with `error` when a credential was sent and refused. */
                    "WWW-Authenticate"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description Authenticated but not permitted (missing role). */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The requested resource does not exist. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request conflicts with the current state of the resource. */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request body, or a capsule file the route reads, exceeds a size limit. */
            413: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request does not match its schema (`detail`), or its content is refused. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"] | components["schemas"]["ErrorEnvelope"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            500: components["responses"]["CapsuleIntegrity"];
            /** @description The server is busy or cannot reach what it reads; retry after `Retry-After`. */
            503: {
                headers: {
                    /** @description Seconds to wait before a retry. */
                    "Retry-After"?: number;
                    /** @description `busy` when the request was refused before any of it was handled, so sending it again is safe. */
                    "X-Nova-Admission"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
        };
    };
    delete_capsule_v0_capsules__run_id__delete: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path: {
                run_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["CapsuleDeleted"];
                };
            };
            /** @description Invalid request parameters or body. */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            401: components["responses"]["UnauthenticatedOrStale"];
            403: components["responses"]["Forbidden"];
            /** @description The requested resource does not exist. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request conflicts with the current state of the resource. */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            /** @description The operation failed on the server. */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            501: components["responses"]["NotWithObjectStore"];
            503: components["responses"]["Unavailable"];
            /** @description The server's storage is full; the request changed nothing. */
            507: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
        };
    };
    submitCapsuleScore: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path: {
                run_id: string;
            };
            cookie?: never;
        };
        /** @description The externally-computed evaluation record to append (ADR-0119). */
        requestBody: {
            content: {
                "application/json": {
                    /** Created At */
                    created_at?: string | null;
                    /** Eval Card Digest */
                    eval_card_digest: string;
                    /** Evaluator Id */
                    evaluator_id: string;
                    /** Name */
                    name: string;
                    /** Run Id */
                    run_id?: string | null;
                    /** Score Id */
                    score_id?: string | null;
                    significance?: {
                        /** Ci High */
                        ci_high: number;
                        /** Ci Low */
                        ci_low: number;
                        /** Confidence */
                        confidence: number;
                        /** Method */
                        method: string;
                    } | null;
                    /**
                     * ScoreSource
                     * @description Provenance of a score (requirement 1, NF-010).
                     *
                     *     ``heuristic`` and ``code`` scorers run offline on stored capsules at zero token
                     *     cost; only ``judge`` scorers may spend tokens, and only on sampled subjects.
                     * @enum {string}
                     */
                    source: "human" | "heuristic" | "code" | "judge";
                    /** Subject */
                    subject: string;
                    /**
                     * Subject Kind
                     * @default span
                     */
                    subject_kind?: string;
                    /** Supersedes */
                    supersedes?: string | null;
                    /** Value */
                    value: boolean | number | string;
                    /**
                     * ScoreValueType
                     * @description The type of a score value (requirement 1).
                     * @enum {string}
                     */
                    value_type: "boolean" | "categorical" | "numeric";
                };
            };
        };
        responses: {
            /** @description Idempotent replay — `score_id` was already present with an identical body, so no second line was appended. The body is the same as the 201; only the status differs. */
            200: {
                headers: {
                    /** @description Present when a soft storage quota is exceeded: `<kind> <usage>/<limit>`. */
                    "X-NovaFabric-Quota-Warning"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ScoreSubmissionResult"];
                };
            };
            /** @description Score appended. */
            201: {
                headers: {
                    /** @description Present when a soft storage quota is exceeded: `<kind> <usage>/<limit>`. */
                    "X-NovaFabric-Quota-Warning"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ScoreSubmissionResult"];
                };
            };
            /** @description Invalid request parameters or body. */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"] | components["schemas"]["DetailError"];
                };
            };
            /** @description Missing or invalid bearer token. */
            401: {
                headers: {
                    /** @description A `Bearer` challenge (RFC 9110, section 11.6.1), with `error` when a credential was sent and refused. */
                    "WWW-Authenticate"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description Authenticated but not permitted (missing role). */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The requested resource does not exist. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request conflicts with the current state of the resource. */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request body, or a capsule file the route reads, exceeds a size limit. */
            413: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request does not match its schema (`detail`), or its content is refused. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"] | components["schemas"]["ErrorEnvelope"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            501: components["responses"]["NotWithObjectStore"];
            503: components["responses"]["Unavailable"];
        };
    };
    exportEvidence: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path?: never;
            cookie?: never;
        };
        /** @description The capsule to seal into an Evidence Bundle. */
        requestBody: {
            content: {
                "application/json": {
                    /**
                     * Allow Unsafe Skips
                     * @default false
                     */
                    allow_unsafe_skips?: boolean;
                    /**
                     * Require Seal
                     * @description Refuse a capsule that carries no .seal with 409. Off by default: an unsealed capsule still exports. A .seal that fails verification is refused either way.
                     * @default false
                     */
                    require_seal?: boolean;
                    /**
                     * Run Id
                     * @description The capsule run_id to export as evidence: one path segment (no '/', '\', '..', NUL or absolute path), else 400. The server writes the bundle to <evidence dir>/<run_id>.zip and returns the file name as bundle_path (the full path only to an admin); a request naming an output_path is refused with 400.
                     */
                    run_id: string;
                } & {
                    [key: string]: unknown;
                };
            };
        };
        responses: {
            /** @description Bundle accepted; metadata for polling and download. */
            202: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["BundleSummary"];
                };
            };
            /** @description Invalid request parameters or body. */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"] | components["schemas"]["DetailError"];
                };
            };
            /** @description Missing or invalid bearer token. */
            401: {
                headers: {
                    /** @description A `Bearer` challenge (RFC 9110, section 11.6.1), with `error` when a credential was sent and refused. */
                    "WWW-Authenticate"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description Authenticated but not permitted (missing role). */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The requested resource does not exist. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request conflicts with the current state of the resource. */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request body, or a capsule file the route reads, exceeds a size limit. */
            413: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request does not match its schema (`detail`), or its content is refused. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"] | components["schemas"]["ErrorEnvelope"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            500: components["responses"]["CapsuleIntegrity"];
            503: components["responses"]["Unavailable"];
        };
    };
    getEvidenceBundle: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path: {
                bundle_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description The bundle metadata. */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["BundleSummary"];
                };
            };
            /** @description Missing or invalid bearer token. */
            401: {
                headers: {
                    /** @description A `Bearer` challenge (RFC 9110, section 11.6.1), with `error` when a credential was sent and refused. */
                    "WWW-Authenticate"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description Authenticated but not permitted (missing role). */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The requested resource does not exist. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    downloadEvidenceBundle: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path: {
                bundle_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description The bundle archive. */
            200: {
                headers: {
                    /** @description `attachment`, with the file name. */
                    "Content-Disposition"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/zip": unknown;
                };
            };
            /** @description Missing or invalid bearer token. */
            401: {
                headers: {
                    /** @description A `Bearer` challenge (RFC 9110, section 11.6.1), with `error` when a credential was sent and refused. */
                    "WWW-Authenticate"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description Authenticated but not permitted (missing role). */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The requested resource does not exist. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    blast_radius_v0_lineage_blast_radius_get: {
        parameters: {
            query: {
                ref: string;
                kind?: string | null;
                depth?: number;
            };
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LineageWalkResponse"];
                };
            };
            /** @description Invalid request parameters or body. */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    list_lineage_nodes_v0_lineage_nodes_get: {
        parameters: {
            query?: {
                limit?: number;
                cursor?: string | null;
                kind?: string | null;
            };
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    /** @description `true` when the request used a legacy offset cursor (ADR-0188). */
                    Deprecation?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LineageNodeListResponse"];
                };
            };
            /** @description Invalid request parameters or body. */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    provenance_v0_lineage_provenance_get: {
        parameters: {
            query: {
                ref: string;
                kind?: string | null;
                depth?: number;
            };
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LineageWalkResponse"];
                };
            };
            /** @description Invalid request parameters or body. */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    replay_chain_v0_lineage_replay_chain_get: {
        parameters: {
            query: {
                run_id: string;
            };
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ReplayChainResponse"];
                };
            };
            /** @description Invalid request parameters or body. */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    list_orgs_v0_orgs_get: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["OrgListResponse"];
                };
            };
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    create_org_v0_orgs_post: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["CreateOrgRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["OrgResponse"];
                };
            };
            400: components["responses"]["MalformedBody"];
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            /** @description The request conflicts with the current state of the resource. */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            413: components["responses"]["PayloadTooLarge"];
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            /** @description Not supported by this server's configuration. */
            501: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            503: components["responses"]["Unavailable"];
        };
    };
    get_org_v0_orgs__org_id__get: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path: {
                org_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["OrgResponse"];
                };
            };
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            /** @description The requested resource does not exist. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    delete_org_v0_orgs__org_id__delete: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path: {
                org_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DeletedById"];
                };
            };
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            /** @description The requested resource does not exist. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request conflicts with the current state of the resource. */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    schedule_replay_v0_replays_post: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /**
                     * Mode
                     * @enum {string}
                     */
                    mode: "forensic" | "mocked" | "dry_run";
                    /**
                     * Run Id
                     * @description The capsule to replay.
                     */
                    run_id: string;
                } & {
                    [key: string]: unknown;
                };
            };
        };
        responses: {
            /** @description Successful Response */
            202: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ReplayJob"];
                };
            };
            /** @description Invalid request parameters or body. */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"] | components["schemas"]["DetailError"];
                };
            };
            401: components["responses"]["Unauthenticated"];
            /** @description Role too low, or `mocked` mode while `replays.allow_mocked` is off (`server_execution_disabled`). */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The requested resource does not exist. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request conflicts with the current state of the resource. */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request body, or a capsule file the route reads, exceeds a size limit. */
            413: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            501: components["responses"]["NotWithObjectStore"];
            503: components["responses"]["Unavailable"];
        };
    };
    get_replay_v0_replays__replay_id__get: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path: {
                replay_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ReplayJob"];
                };
            };
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            /** @description The requested resource does not exist. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request does not match its schema (`detail`), or its content is refused. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"] | components["schemas"]["ErrorEnvelope"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            501: components["responses"]["NotWithObjectStore"];
            503: components["responses"]["Unavailable"];
        };
    };
    cancel_replay_v0_replays__replay_id__delete: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path: {
                replay_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ReplayJob"];
                };
            };
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            /** @description The requested resource does not exist. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request conflicts with the current state of the resource. */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request does not match its schema (`detail`), or its content is refused. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"] | components["schemas"]["ErrorEnvelope"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            501: components["responses"]["NotWithObjectStore"];
            503: components["responses"]["Unavailable"];
        };
    };
    replay_events_v0_replays__replay_id__events_get: {
        parameters: {
            query?: {
                /** @description Resume after this event id. It wins over the header of the same name. */
                "Last-Event-ID"?: string | null;
            };
            header?: {
                /** @description Resume after this event id; a standard event-stream client sends it when it reconnects. An id this stream did not send starts it from the first event. */
                "Last-Event-ID"?: string | null;
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path: {
                replay_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Server-sent events, until the replay ends. */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "text/event-stream": string;
                };
            };
            /** @description The replay has ended and the client has its final event, or every numbered event: do not reconnect. `GET /v0/replays/{replay_id}` has the final state. */
            204: {
                headers: {
                    [name: string]: unknown;
                };
                content?: never;
            };
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            /** @description The requested resource does not exist. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request does not match its schema (`detail`), or its content is refused. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"] | components["schemas"]["ErrorEnvelope"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            501: components["responses"]["NotWithObjectStore"];
            503: components["responses"]["Unavailable"];
        };
    };
    get_registration_suggestions_v0_runs_suggest_register_get: {
        parameters: {
            query?: {
                capsule_limit?: number;
            };
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["SuggestionsResponse"];
                };
            };
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            /** @description The request conflicts with the current state of the resource. */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request body, or a capsule file the route reads, exceeds a size limit. */
            413: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            501: components["responses"]["NotWithObjectStore"];
            503: components["responses"]["Unavailable"];
        };
    };
    get_seal_policy_v0_seal_policy_get: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["PolicyResponse"];
                };
            };
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            /** @description The requested resource does not exist. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request does not match its schema (`detail`), or its content is refused. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"] | components["schemas"]["ErrorEnvelope"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    list_seal_proposals_v0_seal__capsule_id__proposals_get: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path: {
                capsule_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ProposalSummary"][];
                };
            };
            /** @description Invalid request parameters or body. */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            /** @description The request body, or a capsule file the route reads, exceeds a size limit. */
            413: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    verify_seal_chain_v0_seal__capsule_id__verify_post: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path: {
                capsule_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["VerifyResponse"];
                };
            };
            /** @description Invalid request parameters or body. */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            /** @description The request conflicts with the current state of the resource. */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request does not match its schema (`detail`), or its content is refused. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"] | components["schemas"]["ErrorEnvelope"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            500: components["responses"]["CapsuleIntegrity"];
            503: components["responses"]["Unavailable"];
        };
    };
    list_service_accounts_v0_service_accounts_get: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ServiceAccountListResponse"];
                };
            };
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    create_service_account_v0_service_accounts_post: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["CreateServiceAccountRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ServiceAccountCreated"];
                };
            };
            /** @description Invalid request parameters or body. */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"] | components["schemas"]["DetailError"];
                };
            };
            401: components["responses"]["UnauthenticatedOrStale"];
            403: components["responses"]["Forbidden"];
            /** @description The request conflicts with the current state of the resource. */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            413: components["responses"]["PayloadTooLarge"];
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    disable_service_account_v0_service_accounts__account_id__disable_post: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path: {
                account_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ServiceAccountDisabled"];
                };
            };
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            /** @description The requested resource does not exist. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    get_usage_v0_usage_get: {
        parameters: {
            query?: {
                period?: string | null;
                workspace?: string | null;
                limit?: number;
                cursor?: string | null;
            };
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["UsageResponse"];
                };
            };
            /** @description Invalid request parameters or body. */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            /** @description More workspaces than one answer holds. */
            413: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            501: components["responses"]["NotWithObjectStore"];
            503: components["responses"]["Unavailable"];
        };
    };
    export_usage_v0_usage_export_get: {
        parameters: {
            query?: {
                /** @description First period YYYY-MM (default: current UTC period). */
                from?: string | null;
                /** @description Last period YYYY-MM, inclusive (default: `from`). At most 120 periods. */
                to?: string | null;
                /** @description `csv` or `ndjson`. */
                format?: string;
                /** @description Only this workspace slug. */
                workspace?: string | null;
                /** @description Only this org slug. */
                org?: string | null;
            };
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Chargeback rows as an attachment (RFC 4180 CSV or NDJSON). */
            200: {
                headers: {
                    /** @description `attachment`, with the file name. */
                    "Content-Disposition"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/x-ndjson": string;
                    "text/csv": string;
                };
            };
            /** @description Invalid period, period range or format. */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            /** @description More rows than one export holds. */
            413: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            501: components["responses"]["NotWithObjectStore"];
            /** @description Registry exists but could not be read, e.g. locked. */
            503: {
                headers: {
                    /** @description Seconds to wait before a retry. */
                    "Retry-After"?: number;
                    /** @description `busy` when the request was refused before any of it was handled, so sending it again is safe. */
                    "X-Nova-Admission"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
        };
    };
    version_v0_version_get: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["VersionResponse"];
                };
            };
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    list_webhooks_v0_webhooks_get: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["WebhookListResponse"];
                };
            };
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            /** @description The request does not match its schema (`detail`), or its content is refused. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"] | components["schemas"]["ErrorEnvelope"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    create_webhook_v0_webhooks_post: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["CreateWebhookRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["WebhookCreated"];
                };
            };
            /** @description Invalid request parameters or body. */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"] | components["schemas"]["DetailError"];
                };
            };
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            413: components["responses"]["PayloadTooLarge"];
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    get_webhook_v0_webhooks__hook_id__get: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path: {
                hook_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["WebhookResponse"];
                };
            };
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            /** @description The requested resource does not exist. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request does not match its schema (`detail`), or its content is refused. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"] | components["schemas"]["ErrorEnvelope"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    delete_webhook_v0_webhooks__hook_id__delete: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path: {
                hook_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["WebhookDeleted"];
                };
            };
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            /** @description The requested resource does not exist. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request does not match its schema (`detail`), or its content is refused. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"] | components["schemas"]["ErrorEnvelope"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    update_webhook_v0_webhooks__hook_id__patch: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path: {
                hook_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["UpdateWebhookRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["WebhookResponse"];
                };
            };
            /** @description Invalid request parameters or body. */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"] | components["schemas"]["DetailError"];
                };
            };
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            /** @description The requested resource does not exist. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            413: components["responses"]["PayloadTooLarge"];
            /** @description The request does not match its schema (`detail`), or its content is refused. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"] | components["schemas"]["ErrorEnvelope"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    list_deliveries_v0_webhooks__hook_id__deliveries_get: {
        parameters: {
            query?: {
                /** @description Only deliveries in this state; an unknown state matches none. */
                status?: string | null;
                cursor?: string | null;
                /** @description Rows per page. A value outside 1 to 500 is clamped, not refused. */
                limit?: number;
            };
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path: {
                hook_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["WebhookDeliveryListResponse"];
                };
            };
            /** @description Invalid request parameters or body. */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            /** @description The requested resource does not exist. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request does not match its schema (`detail`), or its content is refused. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"] | components["schemas"]["ErrorEnvelope"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    redeliver_v0_webhooks__hook_id__deliveries__delivery_id__redeliver_post: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path: {
                hook_id: string;
                delivery_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            202: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["WebhookRedelivered"];
                };
            };
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            /** @description The requested resource does not exist. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request conflicts with the current state of the resource. */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request does not match its schema (`detail`), or its content is refused. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"] | components["schemas"]["ErrorEnvelope"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    ping_webhook_v0_webhooks__hook_id__ping_post: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path: {
                hook_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            202: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["WebhookPinged"];
                };
            };
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            /** @description The requested resource does not exist. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request conflicts with the current state of the resource. */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request does not match its schema (`detail`), or its content is refused. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"] | components["schemas"]["ErrorEnvelope"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    list_workspaces_v0_workspaces_get: {
        parameters: {
            query?: {
                org_id?: string | null;
            };
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["WorkspaceListResponse"];
                };
            };
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    create_workspace_v0_workspaces_post: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["CreateWorkspaceRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["WorkspaceCreated"];
                };
            };
            400: components["responses"]["MalformedBody"];
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            /** @description The requested resource does not exist. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request conflicts with the current state of the resource. */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            413: components["responses"]["PayloadTooLarge"];
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    get_workspace_v0_workspaces__ws_id__get: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path: {
                ws_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["WorkspaceResponse"];
                };
            };
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            /** @description The requested resource does not exist. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    delete_workspace_v0_workspaces__ws_id__delete: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path: {
                ws_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DeletedById"];
                };
            };
            401: components["responses"]["Unauthenticated"];
            403: components["responses"]["Forbidden"];
            /** @description The requested resource does not exist. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description The request conflicts with the current state of the resource. */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    grant_membership_v0_workspaces__ws_id__memberships_post: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path: {
                ws_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["MembershipRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["MembershipGranted"];
                };
            };
            400: components["responses"]["MalformedBody"];
            401: components["responses"]["UnauthenticatedOrStale"];
            403: components["responses"]["Forbidden"];
            /** @description The requested resource does not exist. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            413: components["responses"]["PayloadTooLarge"];
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
    revoke_membership_v0_workspaces__ws_id__memberships__principal___role__delete: {
        parameters: {
            query?: never;
            header?: {
                /** @description The workspace slug the caller means to act in. Read only for a workspace-bound API key while binding is enforced: another workspace is refused with 403. A `workspace` query parameter is checked the same way. */
                "X-NovaFabric-Workspace"?: components["parameters"]["X-NovaFabric-Workspace"];
            };
            path: {
                ws_id: string;
                principal: string;
                role: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["MembershipRevoked"];
                };
            };
            401: components["responses"]["UnauthenticatedOrStale"];
            403: components["responses"]["Forbidden"];
            /** @description The requested resource does not exist. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ErrorEnvelope"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            429: components["responses"]["TooManyRequests"];
            503: components["responses"]["Unavailable"];
        };
    };
}
