# AIDP UI Step-by-Step Setup Guide (`fdl-staging` AD Groups)

Step-by-step procedures to map your three Active Directory groups to AIDP roles across the AIDP control plane UIs:

- `dbx-fdl-admin-staging` → role `fdl-admin-staging`
- `dbx-fdl-engineer-staging` → role `fdl-engineer-staging`
- `dbx-fdl-viewer-staging` → role `fdl-viewer-staging`

> Note: Exact button labels vary slightly by Dell AIDP / Starburst / ObjectScale release; each step lists the navigation path, required field values, and the matching file in `permissions/<role>/` to paste or verify.

---

## Step 1 — Import AD Groups into Keycloak (`aidp-staging` realm)

1. Sign in to the **Keycloak Admin Console** and select the **`aidp-staging`** realm.
2. Go to **User federation → Active Directory / LDAP provider → Mappers → Add mapper**.
3. Create a **group-ldap-mapper** with:
   - **Name**: `ad-fdl-staging-groups`
   - **LDAP Groups DN**: your AD groups OU (e.g. `OU=AIDP-Groups,DC=corp,DC=example,DC=com`)
   - **Group Name LDAP Attribute**: `cn`
   - **LDAP Filter**: `(|(cn=dbx-fdl-admin-staging)(cn=dbx-fdl-engineer-staging)(cn=dbx-fdl-viewer-staging))`
   - **Mode**: `READ_ONLY` (AD remains the single source of truth)
   - **User Groups Retrieve Strategy**: `LOAD_GROUPS_BY_MEMBER_ATTRIBUTE`
4. Click **Save**, then click **Action → Sync LDAP groups to Keycloak**.
5. Verify under **Groups** that all three groups appear:
   - `dbx-fdl-admin-staging`
   - `dbx-fdl-engineer-staging`
   - `dbx-fdl-viewer-staging`
6. Ensure the OIDC **`groups`** claim is emitted to downstream AIDP engines:
   - Go to **Client scopes → `groups` → Mappers → `group-membership`**.
   - Confirm **Token Claim Name** = `groups`, **Full group path** = `OFF` (so tokens emit `dbx-fdl-engineer-staging`, not `/dbx-fdl-engineer-staging`), and **Add to ID token / Access token / Userinfo** = `ON`.

---

## Step 2 — Create Roles & Grants in Data Analytics Engine (Starburst / Trino UI)

Sign in to the **Data Analytics Engine UI** as a `sysadmin` / break-glass administrator.

### 2.1 Create the 3 Roles and Bind AD Groups
Navigate to **Access control → Roles and privileges → Create role** and repeat for each role:

| Role name | Description | Assigned Group (from OIDC `groups` claim) |
|---|---|---|
| `fdl-admin-staging` | FDL staging admin (schema owner + system catalog) | `dbx-fdl-admin-staging` |
| `fdl-engineer-staging` | FDL staging pipeline engineer (RW, PII masked) | `dbx-fdl-engineer-staging` |
| `fdl-viewer-staging` | FDL staging read-only consumer (`consumption` only) | `dbx-fdl-viewer-staging` |

In each role's **Assignments** tab, click **Assign group**, enter the exact AD group name, and save.

### 2.2 Grant Privileges per Role
Open each role's **Privileges** tab and click **Add privilege** (matches `permissions/<role>/trino-grants.json`):

1. **`fdl-admin-staging`** (`permissions/fdl-admin-staging/trino-grants.json`):
   - **System**: `View all queries`, `Kill any query`, `Read system information`
   - **Catalog `iceberg` → Schemas `staging_fdl_raw`, `staging_fdl_curated`, `staging_fdl_consumption`**:
     `Create schema`, `Drop schema`, `Create table`, `Drop table`, `Alter table`, `Select`, `Insert`, `Update`, `Delete`, `Show`
2. **`fdl-engineer-staging`** (`permissions/fdl-engineer-staging/trino-grants.json`):
   - **Catalog `iceberg` → Schemas `staging_fdl_raw`, `staging_fdl_curated` (non-PII tables), `staging_fdl_consumption`**:
     `Select`, `Insert`, `Update`, `Delete`, `Show`
   - **PII-masked table `iceberg.staging_fdl_curated.accounts`**: grant `Select` / `Show` only (Trino rejects writes to tables with active column masks; writes to PII tables run via `fdl-admin-staging` or the pipeline service account).
   - **Column masks** (**Access control → Column masks → Add mask**):
     - Target: `iceberg.staging_fdl_curated.accounts`, column `email`, role `fdl-engineer-staging`, mask expression: `'***@masked.invalid'`
     - Target: `iceberg.staging_fdl_curated.accounts`, column `ssn_last4`, role `fdl-engineer-staging`, mask expression: `'XXXX'`
3. **`fdl-viewer-staging`** (`permissions/fdl-viewer-staging/trino-grants.json`):
   - **Catalog `iceberg` → Schema `staging_fdl_consumption` → All tables**: `Select`, `Show` only.
   - Leave `staging_fdl_raw`, `staging_fdl_curated`, all write actions, and `system` catalog **unassigned** (deny by default).

---

## Step 3 — Map AD Groups in ObjectScale UI (S3 Storage)

Sign in to the **Dell ObjectScale Portal** → **Identity & Access (IAM)**:

1. Create three IAM Policies by pasting the JSON from each role folder:
   - `fdl-admin-staging-s3` ← `permissions/fdl-admin-staging/objectscale-policy.json`
   - `fdl-engineer-staging-s3` ← `permissions/fdl-engineer-staging/objectscale-policy.json`
   - `fdl-viewer-staging-s3` ← `permissions/fdl-viewer-staging/objectscale-policy.json` (explicit `Deny` on `s3:*`)
2. Go to **Groups / OIDC Role Mapping** and bind each AD group to its policy:
   - `dbx-fdl-admin-staging` → `fdl-admin-staging-s3`
   - `dbx-fdl-engineer-staging` → `fdl-engineer-staging-s3`
   - `dbx-fdl-viewer-staging` → `fdl-viewer-staging-s3`

---

## Step 4 — Map AD Groups in Kubernetes & Grafana UI

1. **Kubernetes** (OIDC `groups` claim configured on kube-apiserver):
   ```bash
   kubectl create namespace fdl-staging --dry-run=client -o yaml | kubectl apply -f -
   kubectl apply -f roles/fdl-staging/permissions/fdl-admin-staging/k8s-rbac.yaml
   kubectl apply -f roles/fdl-staging/permissions/fdl-engineer-staging/k8s-rbac.yaml
   kubectl apply -f roles/fdl-staging/permissions/fdl-viewer-staging/k8s-rbac.yaml
   ```
2. **Grafana UI** (**Administration → Authentication → Generic OAuth**):
   - Set **Role attribute path** so `dbx-fdl-admin-staging` does **not** gain organization-wide Grafana `Admin`:
     `contains(groups[*], 'dbx-fdl-admin-staging') && 'Editor' || contains(groups[*], 'dbx-fdl-engineer-staging') && 'Editor' || contains(groups[*], 'dbx-fdl-viewer-staging') && 'Viewer'`
   - Scope dashboard/alert administration to the **`fdl-staging`** folder only: create a Grafana Team mapped to AD group `dbx-fdl-admin-staging` (via Team Sync) and grant that team **Admin** permission on the `fdl-staging` folder and its alert rules.

---

## Step 5 — Verify End-to-End with Test Users

Sign in (or run `scripts/test_roles.py` on `labs/env`) as one user per AD group and confirm:
1. `dbx-fdl-admin-staging`: can query `system.runtime.queries`, write `staging_fdl_raw`, and see unmasked `email` / `ssn_last4` in `staging_fdl_curated.accounts`.
2. `dbx-fdl-engineer-staging`: blocked from `system.runtime.queries`, can insert into `staging_fdl_raw` and `staging_fdl_consumption`, and sees `'***@masked.invalid'` / `'XXXX'` in `staging_fdl_curated.accounts`.
3. `dbx-fdl-viewer-staging`: can `SELECT` from `staging_fdl_consumption.daily_summary`, and receives `Access Denied` on `staging_fdl_raw`, `staging_fdl_curated`, `system.runtime.queries`, and any `INSERT`/`UPDATE`/`DELETE`.
