#!/usr/bin/env python3
"""Static DDL validator for LingShu DM8 control-plane and Apache Doris data-plane SQL scripts.

Uses Python standard library only. Exits with code 0 when all checks pass, 1 otherwise.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

SQL_DIR = Path(__file__).resolve().parent

EXPECTED_FILES: Dict[str, str] = {
    "01_dm8_governance_meta.sql": "DM8",
    "02_doris_multimodal_cdm.sql": "DORIS",
    "03_dm8_rbac_approval_mapping.sql": "DM8",
    "04_doris_vector_and_lineage.sql": "DORIS",
    "05_dm8_annotation_and_dataset.sql": "DM8",
}

# Known global-scope metadata tables in baseline 01_dm8_governance_meta.sql
DM8_GLOBAL_SCOPE_TABLES: Set[str] = {
    "STD_CONCEPT_MAPPING",
    "FUSION_WINDOW_POLICY",
}

EXPECTED_TABLES_BY_FILE: Dict[str, Set[str]] = {
    "01_dm8_governance_meta.sql": {
        "SYS_WORKSPACE_TENANT",
        "GOV_DATASOURCE_CONN",
        "GOV_IMPORT_BATCH",
        "CDM_EMPI_MASTER",
        "VAULT_IDENTITY_MAP",
        "GOV_QC_RULE",
        "GOV_QC_ISSUE",
        "STD_CONCEPT_MAPPING",
        "FUSION_WINDOW_POLICY",
        "GOV_ARCHIVE_LEDGER",
        "SYS_AUDIT_CHAIN",
    },
    "02_doris_multimodal_cdm.sql": {
        "ods_unified_staging_event",
        "cdm_person",
        "cdm_visit_occurrence",
        "cdm_episode_fusion",
        "cdm_measurement_lis",
        "cdm_note_nlp_qwen",
        "mi_image_occurrence",
        "mi_image_feature",
    },
    "03_dm8_rbac_approval_mapping.sql": {
        "SYS_USER",
        "SYS_ROLE",
        "SYS_USER_ROLE",
        "VAULT_APPROVAL_ORDER",
        "GOV_FIELD_MAPPING_TEMPLATE",
        "EMPI_REVIEW_QUEUE",
        "GOV_DATA_LINEAGE",
        "GOV_ASYNC_JOB",
    },
    "04_doris_vector_and_lineage.sql": {
        "cdm_episode_search_index",
        "dws_dept_quality_daily",
        "dwd_archive_version_history",
    },
    "05_dm8_annotation_and_dataset.sql": {
        "GOV_FUSION_MANUAL_LINK",
        "GOV_ANNOTATION_TASK",
        "MI_IMAGE_ROI_ANNOTATION",
        "GOV_RESEARCH_DATASET",
        "GOV_DATASET_PATIENT_SPLIT",
        "MI_PATHOLOGY_SLIDE",
        "MI_PATHOLOGY_ANNOTATION",
        "GOV_PREANNOTATION_ENGINE",
    },
}

DM8_EXT_REQUIRED_COLUMNS: Dict[str, Sequence[str]] = {
    "SYS_USER": ("TENANT_ID", "PASSWORD_SM3_HASH", "DEPT_SCOPE_TYPE", "STATUS"),
    "SYS_ROLE": ("TENANT_ID", "ROLE_CODE", "PERMISSIONS_JSON"),
    "SYS_USER_ROLE": ("TENANT_ID", "USER_ID", "ROLE_ID"),
    "VAULT_APPROVAL_ORDER": (
        "TENANT_ID",
        "APPLICANT_ID",
        "FIRST_APPROVER_ID",
        "SECOND_APPROVER_ID",
        "ORDER_STATUS",
        "TEMP_TOKEN_SM3_HASH",
        "TOKEN_EXPIRE_AT",
    ),
    "GOV_FIELD_MAPPING_TEMPLATE": (
        "TENANT_ID",
        "SOURCE_TYPE",
        "HEADER_FINGERPRINT",
        "MAPPING_RULES_JSON",
        "TEMPLATE_VERSION",
    ),
    "EMPI_REVIEW_QUEUE": (
        "TENANT_ID",
        "CANDIDATE_PERSON_ID_A",
        "CANDIDATE_PERSON_ID_B",
        "SIMILARITY_SCORE",
        "REVIEW_DECISION",
    ),
    "GOV_DATA_LINEAGE": (
        "TENANT_ID",
        "SOURCE_OBJECT",
        "TARGET_OBJECT",
        "OPERATOR_OR_RULE_CODE",
        "BATCH_ID",
    ),
    "GOV_ASYNC_JOB": (
        "TENANT_ID",
        "JOB_TYPE",
        "PROGRESS_PCT",
        "RETRY_COUNT",
        "ERROR_STACK_CLOB",
        "NPU_NODE_ID",
    ),
}

VALID_DDL_PREFIX_RE = re.compile(
    r"^(CREATE\s+(?:SCHEMA|DATABASE|TABLE|UNIQUE\s+INDEX|INDEX)|SET\s+SCHEMA|USE|COMMENT\s+ON\s+(?:TABLE|COLUMN))\b",
    re.IGNORECASE,
)

CREATE_TABLE_RE = re.compile(
    r'^CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(?:"([^"]+)"|([A-Za-z_][A-Za-z0-9_]*))\s*\(',
    re.IGNORECASE,
)

CREATE_INDEX_RE = re.compile(
    r'^CREATE\s+(?:UNIQUE\s+)?INDEX\s+(?:"([^"]+)"|([A-Za-z_][A-Za-z0-9_]*))\s+ON\s+'
    r'(?:"([^"]+)"|([A-Za-z_][A-Za-z0-9_]*))\s*\(([^)]+)\)',
    re.IGNORECASE,
)

INLINE_INDEX_RE = re.compile(
    r"\bINDEX\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]+)\)\s+USING\s+INVERTED",
    re.IGNORECASE,
)

DORIS_KEY_RE = re.compile(
    r"\b(UNIQUE|AGGREGATE|DUPLICATE)\s+KEY\s*\(([^)]+)\)",
    re.IGNORECASE,
)

DORIS_DIST_HASH_RE = re.compile(
    r"\bDISTRIBUTED\s+BY\s+HASH\s*\(([^)]+)\)\s+BUCKETS\s+(\d+|AUTO)\b",
    re.IGNORECASE,
)

DORIS_REPLICATION_RE = re.compile(
    r'"replication_num"\s*=\s*"1"',
    re.IGNORECASE,
)

DORIS_AGG_TYPE_RE = re.compile(
    r"\b(SUM|MAX|MIN|REPLACE|REPLACE_IF_NOT_NULL|HLL_UNION|BITMAP_UNION|QUANTILE_UNION|GENERIC)\b",
    re.IGNORECASE,
)


@dataclass
class IndexInfo:
    file_name: str
    name: str
    table_name: str
    columns: List[str]


@dataclass
class TableInfo:
    file_name: str
    dialect: str
    name: str
    quoted: bool
    columns: Dict[str, str]
    column_order: List[str]
    body_sql: str
    tail_sql: str
    raw_sql: str


@dataclass
class FileReport:
    file_name: str
    dialect: str
    statement_count: int = 0
    tables: List[TableInfo] = field(default_factory=list)
    indexes: List[IndexInfo] = field(default_factory=list)
    comment_count: int = 0
    parens_balanced: bool = True
    errors: List[str] = field(default_factory=list)


def strip_comments_and_check_lexical(
    sql_text: str, file_name: str
) -> Tuple[str, List[str]]:
    """Strip SQL comments while respecting quoted strings/identifiers and checking lexical balance."""
    out: List[str] = []
    errors: List[str] = []
    i = 0
    n = len(sql_text)
    line = 1
    paren_depth = 0

    while i < n:
        ch = sql_text[i]
        nxt = sql_text[i + 1] if i + 1 < n else ""

        if ch == "\n":
            line += 1
            out.append(ch)
            i += 1
            continue

        # Single-line comment
        if ch == "-" and nxt == "-":
            i += 2
            while i < n and sql_text[i] != "\n":
                i += 1
            continue

        # Block comment
        if ch == "/" and nxt == "*":
            start_line = line
            i += 2
            closed = False
            while i < n:
                if sql_text[i] == "\n":
                    line += 1
                    out.append("\n")
                if sql_text[i] == "*" and i + 1 < n and sql_text[i + 1] == "/":
                    i += 2
                    closed = True
                    break
                i += 1
            if not closed:
                errors.append(f"[{file_name}:{start_line}] Unclosed block comment '/*'")
            continue

        # Single-quoted string literal
        if ch == "'":
            start_line = line
            out.append(ch)
            i += 1
            closed = False
            while i < n:
                c = sql_text[i]
                out.append(c)
                if c == "\n":
                    line += 1
                if c == "'" and i + 1 < n and sql_text[i + 1] == "'":
                    out.append("'")
                    i += 2
                    continue
                if c == "'":
                    i += 1
                    closed = True
                    break
                i += 1
            if not closed:
                errors.append(f"[{file_name}:{start_line}] Unclosed single-quoted literal")
            continue

        # Double-quoted identifier or Doris property key/value
        if ch == '"':
            start_line = line
            out.append(ch)
            i += 1
            closed = False
            while i < n:
                c = sql_text[i]
                out.append(c)
                if c == "\n":
                    line += 1
                if c == '"' and i + 1 < n and sql_text[i + 1] == '"':
                    out.append('"')
                    i += 2
                    continue
                if c == '"':
                    i += 1
                    closed = True
                    break
                i += 1
            if not closed:
                errors.append(f"[{file_name}:{start_line}] Unclosed double-quoted literal/identifier")
            continue

        if ch == "(":
            paren_depth += 1
        elif ch == ")":
            paren_depth -= 1
            if paren_depth < 0:
                errors.append(f"[{file_name}:{line}] Unmatched closing parenthesis ')'")
                paren_depth = 0

        out.append(ch)
        i += 1

    if paren_depth != 0:
        errors.append(f"[{file_name}] Unbalanced parentheses: remaining open depth = {paren_depth}")

    return "".join(out), errors


def split_statements(clean_sql: str, file_name: str) -> Tuple[List[str], List[str]]:
    """Split comment-stripped SQL into statements terminated by ';', respecting quotes."""
    statements: List[str] = []
    errors: List[str] = []
    buf: List[str] = []
    in_single = False
    in_double = False
    i = 0
    n = len(clean_sql)

    while i < n:
        ch = clean_sql[i]
        if ch == "'" and not in_double:
            if in_single and i + 1 < n and clean_sql[i + 1] == "'":
                buf.append("''")
                i += 2
                continue
            in_single = not in_single
            buf.append(ch)
            i += 1
            continue
        if ch == '"' and not in_single:
            if in_double and i + 1 < n and clean_sql[i + 1] == '"':
                buf.append('""')
                i += 2
                continue
            in_double = not in_double
            buf.append(ch)
            i += 1
            continue

        if ch == ";" and not in_single and not in_double:
            stmt = "".join(buf).strip()
            if not stmt:
                errors.append(f"[{file_name}] Empty DDL statement detected before ';'")
            else:
                statements.append(stmt)
            buf = []
            i += 1
            continue

        buf.append(ch)
        i += 1

    trailing = "".join(buf).strip()
    if trailing:
        errors.append(f"[{file_name}] Unterminated trailing SQL fragment without ';': {trailing[:60]!r}")

    return statements, errors


def check_statement_parens(stmt: str) -> bool:
    """Return True if parentheses in a single comment-stripped statement are balanced."""
    depth = 0
    in_single = False
    in_double = False
    i = 0
    n = len(stmt)
    while i < n:
        ch = stmt[i]
        if ch == "'" and not in_double:
            if in_single and i + 1 < n and stmt[i + 1] == "'":
                i += 2
                continue
            in_single = not in_single
        elif ch == '"' and not in_single:
            if in_double and i + 1 < n and stmt[i + 1] == '"':
                i += 2
                continue
            in_double = not in_double
        elif not in_single and not in_double:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth < 0:
                    return False
        i += 1
    return depth == 0


def extract_table_body_and_tail(stmt: str, open_paren_idx: int) -> Optional[Tuple[str, str]]:
    """Find matching ')' for CREATE TABLE body and split into (body, tail)."""
    depth = 0
    in_single = False
    in_double = False
    i = open_paren_idx
    n = len(stmt)

    while i < n:
        ch = stmt[i]
        if ch == "'" and not in_double:
            if in_single and i + 1 < n and stmt[i + 1] == "'":
                i += 2
                continue
            in_single = not in_single
        elif ch == '"' and not in_single:
            if in_double and i + 1 < n and stmt[i + 1] == '"':
                i += 2
                continue
            in_double = not in_double
        elif not in_single and not in_double:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    return stmt[open_paren_idx + 1 : i], stmt[i + 1 :].strip()
        i += 1
    return None


def split_top_level_commas(body: str) -> List[str]:
    """Split table body into top-level comma-separated clauses."""
    parts: List[str] = []
    buf: List[str] = []
    depth = 0
    angle_depth = 0
    in_single = False
    in_double = False
    i = 0
    n = len(body)

    while i < n:
        ch = body[i]
        if ch == "'" and not in_double:
            if in_single and i + 1 < n and body[i + 1] == "'":
                buf.append("''")
                i += 2
                continue
            in_single = not in_single
        elif ch == '"' and not in_single:
            if in_double and i + 1 < n and body[i + 1] == '"':
                buf.append('""')
                i += 2
                continue
            in_double = not in_double
        elif not in_single and not in_double:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            elif ch == "<":
                angle_depth += 1
            elif ch == ">" and angle_depth > 0:
                angle_depth -= 1
            elif ch == "," and depth == 0 and angle_depth == 0:
                item = "".join(buf).strip()
                if item:
                    parts.append(item)
                buf = []
                i += 1
                continue
        buf.append(ch)
        i += 1

    last = "".join(buf).strip()
    if last:
        parts.append(last)
    return parts


def parse_columns(body: str) -> Tuple[Dict[str, str], List[str]]:
    """Extract column name -> definition clauses from CREATE TABLE body."""
    columns: Dict[str, str] = {}
    order: List[str] = []
    for clause in split_top_level_commas(body):
        upper = clause.lstrip().upper()
        if upper.startswith(("CONSTRAINT ", "PRIMARY KEY", "UNIQUE ", "INDEX ", "KEY ", "FOREIGN KEY")):
            continue
        m = re.match(r'^(?:"([^"]+)"|([A-Za-z_][A-Za-z0-9_]*))\s+(.+)$', clause.strip(), re.DOTALL)
        if m:
            col_name = m.group(1) or m.group(2)
            col_def = m.group(3).strip()
            columns[col_name] = col_def
            order.append(col_name)
    return columns, order


def clean_ident_list(raw_cols: str) -> List[str]:
    cols: List[str] = []
    for token in raw_cols.split(","):
        cleaned = token.strip().strip('"').strip()
        if cleaned:
            cols.append(cleaned)
    return cols


def validate_file(file_path: Path, dialect: str) -> FileReport:
    report = FileReport(file_name=file_path.name, dialect=dialect)
    if not file_path.exists():
        report.errors.append(f"[{file_path.name}] Missing required SQL file")
        return report

    raw_sql = file_path.read_text(encoding="utf-8")
    if not raw_sql.strip():
        report.errors.append(f"[{file_path.name}] File is empty")
        return report

    clean_sql, lex_errors = strip_comments_and_check_lexical(raw_sql, file_path.name)
    if lex_errors:
        report.parens_balanced = False
        report.errors.extend(lex_errors)

    statements, split_errors = split_statements(clean_sql, file_path.name)
    report.errors.extend(split_errors)
    report.statement_count = len(statements)

    if not statements:
        report.errors.append(f"[{file_path.name}] No DDL statements found")
        return report

    for idx, stmt in enumerate(statements, start=1):
        if not check_statement_parens(stmt):
            report.parens_balanced = False
            report.errors.append(f"[{file_path.name}] Statement #{idx} has unbalanced parentheses")

        if not VALID_DDL_PREFIX_RE.match(stmt):
            report.errors.append(
                f"[{file_path.name}] Statement #{idx} does not start with recognized DDL verb: {stmt[:50]!r}"
            )

        if stmt.upper().startswith("COMMENT ON"):
            report.comment_count += 1
            continue

        idx_match = CREATE_INDEX_RE.match(stmt)
        if idx_match:
            idx_name = idx_match.group(1) or idx_match.group(2)
            tbl_name = idx_match.group(3) or idx_match.group(4)
            idx_cols = clean_ident_list(idx_match.group(5))
            report.indexes.append(
                IndexInfo(file_name=file_path.name, name=idx_name, table_name=tbl_name, columns=idx_cols)
            )
            continue

        tbl_match = CREATE_TABLE_RE.match(stmt)
        if tbl_match:
            quoted_name, plain_name = tbl_match.group(1), tbl_match.group(2)
            table_name = quoted_name or plain_name
            open_paren_idx = tbl_match.end() - 1
            extracted = extract_table_body_and_tail(stmt, open_paren_idx)
            if extracted is None:
                report.parens_balanced = False
                report.errors.append(f"[{file_path.name}] Table {table_name}: cannot match closing ')'")
                continue
            body_sql, tail_sql = extracted
            columns, col_order = parse_columns(body_sql)
            if not columns:
                report.errors.append(f"[{file_path.name}] Table {table_name}: no columns parsed")
            report.tables.append(
                TableInfo(
                    file_name=file_path.name,
                    dialect=dialect,
                    name=table_name,
                    quoted=quoted_name is not None,
                    columns=columns,
                    column_order=col_order,
                    body_sql=body_sql,
                    tail_sql=tail_sql,
                    raw_sql=stmt,
                )
            )
            if dialect == "DORIS":
                for im in INLINE_INDEX_RE.finditer(body_sql):
                    report.indexes.append(
                        IndexInfo(
                            file_name=file_path.name,
                            name=im.group(1),
                            table_name=table_name,
                            columns=clean_ident_list(im.group(2)),
                        )
                    )

    return report


def validate_dm8_rules(reports: Sequence[FileReport], errors: List[str]) -> Dict[str, str]:
    dm8_reports = [r for r in reports if r.dialect == "DM8"]
    seen_indexes: Dict[str, str] = {}
    dm8_table_map: Dict[str, TableInfo] = {}
    total_dm8_tables = 0
    tenant_id_tables = 0
    ext_total = 0
    ext_tenant = 0

    for rep in dm8_reports:
        has_any_tenant_id = False
        for tbl in rep.tables:
            total_dm8_tables += 1
            dm8_table_map[tbl.name] = tbl
            if not tbl.quoted or tbl.name != tbl.name.upper():
                errors.append(
                    f"[{rep.file_name}] DM8 table {tbl.name!r} must use double-quoted UPPERCASE identifier"
                )
            if "PRIMARY KEY" not in tbl.body_sql.upper():
                errors.append(f"[{rep.file_name}] DM8 table {tbl.name} missing PRIMARY KEY constraint")

            has_tenant = "TENANT_ID" in tbl.columns
            if has_tenant:
                has_any_tenant_id = True
                tenant_id_tables += 1
            else:
                if rep.file_name == "03_dm8_rbac_approval_mapping.sql":
                    errors.append(f"[{rep.file_name}] DM8 extension table {tbl.name} missing mandatory TENANT_ID column")
                elif tbl.name not in DM8_GLOBAL_SCOPE_TABLES:
                    errors.append(f"[{rep.file_name}] DM8 table {tbl.name} missing TENANT_ID column")

            if rep.file_name == "03_dm8_rbac_approval_mapping.sql":
                ext_total += 1
                if has_tenant:
                    ext_tenant += 1
                for req_col in DM8_EXT_REQUIRED_COLUMNS.get(tbl.name, ()):
                    if req_col not in tbl.columns:
                        errors.append(f"[{rep.file_name}] DM8 table {tbl.name} missing required column {req_col!r}")

        if not has_any_tenant_id:
            errors.append(f"[{rep.file_name}] DM8 script contains no TENANT_ID column definitions")

        if rep.file_name == "03_dm8_rbac_approval_mapping.sql":
            if not rep.indexes:
                errors.append(f"[{rep.file_name}] Expected standalone CREATE INDEX statements in DM8 extension script")
            if rep.comment_count < len(rep.tables):
                errors.append(f"[{rep.file_name}] Expected COMMENT ON TABLE/COLUMN coverage for all extension tables")

    # Validate DM8 index uniqueness and target table/column validity
    for rep in dm8_reports:
        for idx in rep.indexes:
            norm = idx.name.upper()
            if norm in seen_indexes:
                errors.append(
                    f"[{rep.file_name}] Duplicate DM8 index {idx.name} (already defined in {seen_indexes[norm]})"
                )
            else:
                seen_indexes[norm] = rep.file_name

            target_tbl = dm8_table_map.get(idx.table_name)
            if target_tbl is None:
                errors.append(f"[{rep.file_name}] DM8 index {idx.name} references unknown table {idx.table_name!r}")
            else:
                for col in idx.columns:
                    if col not in target_tbl.columns:
                        errors.append(
                            f"[{rep.file_name}] DM8 index {idx.name} references unknown column {idx.table_name}.{col}"
                        )

    return {
        "dm8_total_tables": str(total_dm8_tables),
        "dm8_tenant_tables": str(tenant_id_tables),
        "dm8_global_exceptions": ", ".join(sorted(DM8_GLOBAL_SCOPE_TABLES)),
        "dm8_ext_tenant_coverage": f"{ext_tenant}/{ext_total}",
        "dm8_index_count": str(len(seen_indexes)),
    }


def validate_doris_rules(reports: Sequence[FileReport], errors: List[str]) -> Dict[str, str]:
    doris_reports = [r for r in reports if r.dialect == "DORIS"]
    total_doris_tables = 0
    dist_hash_ok = 0
    total_inv_indexes = 0
    key_models: Dict[str, int] = {"UNIQUE": 0, "AGGREGATE": 0, "DUPLICATE": 0}
    table_lookup: Dict[str, TableInfo] = {}

    for rep in doris_reports:
        total_inv_indexes += len(rep.indexes)
        for tbl in rep.tables:
            total_doris_tables += 1
            table_lookup[tbl.name] = tbl

            if tbl.quoted or tbl.name != tbl.name.lower():
                errors.append(
                    f"[{rep.file_name}] Doris table {tbl.name!r} must use unquoted lowercase_snake_case identifier"
                )

            key_match = DORIS_KEY_RE.search(tbl.tail_sql)
            if not key_match:
                errors.append(
                    f"[{rep.file_name}] Doris table {tbl.name} missing UNIQUE/AGGREGATE/DUPLICATE KEY clause"
                )
                key_cols: List[str] = []
                key_type = ""
            else:
                key_type = key_match.group(1).upper()
                key_models[key_type] = key_models.get(key_type, 0) + 1
                key_cols = clean_ident_list(key_match.group(2))
                for kc in key_cols:
                    if kc not in tbl.columns:
                        errors.append(f"[{rep.file_name}] Doris table {tbl.name} key column {kc!r} not in table columns")
                if rep.file_name == "04_doris_vector_and_lineage.sql":
                    if tbl.column_order[: len(key_cols)] != key_cols:
                        errors.append(
                            f"[{rep.file_name}] Doris table {tbl.name} key columns {key_cols} must be column prefix"
                        )
                if key_type == "AGGREGATE":
                    key_set = set(key_cols)
                    for col_name, col_def in tbl.columns.items():
                        if col_name not in key_set and not DORIS_AGG_TYPE_RE.search(col_def):
                            errors.append(
                                f"[{rep.file_name}] Doris AGGREGATE KEY table {tbl.name} value column {col_name!r} "
                                "missing aggregate function (SUM/MAX/MIN/REPLACE/...)"
                            )

            dist_match = DORIS_DIST_HASH_RE.search(tbl.tail_sql)
            if not dist_match:
                errors.append(
                    f"[{rep.file_name}] Doris table {tbl.name} missing 'DISTRIBUTED BY HASH(...) BUCKETS ...'"
                )
            else:
                dist_hash_ok += 1
                dist_cols = clean_ident_list(dist_match.group(1))
                for dc in dist_cols:
                    if dc not in tbl.columns:
                        errors.append(
                            f"[{rep.file_name}] Doris table {tbl.name} distribution column {dc!r} not in table columns"
                        )
                    if rep.file_name == "04_doris_vector_and_lineage.sql" and key_cols and dc not in key_cols:
                        errors.append(
                            f"[{rep.file_name}] Doris table {tbl.name} distribution column {dc!r} must be a key column"
                        )

            if not DORIS_REPLICATION_RE.search(tbl.tail_sql):
                errors.append(
                    f"[{rep.file_name}] Doris table {tbl.name} missing PROPERTIES (\"replication_num\" = \"1\")"
                )

        for idx in rep.indexes:
            target_tbl = table_lookup.get(idx.table_name)
            if target_tbl is not None:
                for col in idx.columns:
                    if col not in target_tbl.columns:
                        errors.append(
                            f"[{rep.file_name}] Doris inverted index {idx.name} references unknown column "
                            f"{idx.table_name}.{col}"
                        )

    # Feature assertions for 04_doris_vector_and_lineage.sql
    search_tbl = table_lookup.get("cdm_episode_search_index")
    if search_tbl is not None:
        required_cols = [
            "emr_summary_text",
            "embedding_qwen3_1024",
            "pacs_modality",
            "min_slice_thickness_mm",
            "hba1c_val",
            "archive_version",
            "is_revoked",
        ]
        for col in required_cols:
            if col not in search_tbl.columns:
                errors.append(f"[04_doris_vector_and_lineage.sql] cdm_episode_search_index missing column {col!r}")
        emb_def = search_tbl.columns.get("embedding_qwen3_1024", "").upper()
        if "ARRAY<FLOAT>" not in emb_def:
            errors.append("[04_doris_vector_and_lineage.sql] embedding_qwen3_1024 must have type ARRAY<FLOAT>")
        if not re.search(
            r"INDEX\s+[A-Za-z0-9_]+\s*\(\s*emr_summary_text\s*\)\s+USING\s+INVERTED",
            search_tbl.body_sql,
            re.IGNORECASE,
        ):
            errors.append(
                "[04_doris_vector_and_lineage.sql] cdm_episode_search_index missing USING INVERTED index on emr_summary_text"
            )

    dws_tbl = table_lookup.get("dws_dept_quality_daily")
    if dws_tbl is not None:
        if not re.search(r"\bAGGREGATE\s+KEY\b", dws_tbl.tail_sql, re.IGNORECASE):
            errors.append("[04_doris_vector_and_lineage.sql] dws_dept_quality_daily must use AGGREGATE KEY")

    hist_tbl = table_lookup.get("dwd_archive_version_history")
    if hist_tbl is not None:
        if not re.search(r"\bDUPLICATE\s+KEY\b", hist_tbl.tail_sql, re.IGNORECASE):
            errors.append("[04_doris_vector_and_lineage.sql] dwd_archive_version_history must use DUPLICATE KEY")
        for col in ("archive_no", "archive_version", "is_revoked", "rollback_to_version"):
            if col not in hist_tbl.columns:
                errors.append(
                    f"[04_doris_vector_and_lineage.sql] dwd_archive_version_history missing column {col!r}"
                )

    return {
        "doris_total_tables": str(total_doris_tables),
        "doris_dist_hash_coverage": f"{dist_hash_ok}/{total_doris_tables}",
        "doris_key_models": ", ".join(f"{k}={v}" for k, v in key_models.items()),
        "doris_inverted_indexes": str(total_inv_indexes),
    }


def main() -> int:
    reports: List[FileReport] = []
    global_errors: List[str] = []

    actual_sql_files = sorted(p.name for p in SQL_DIR.glob("*.sql"))
    expected_sql_files = sorted(EXPECTED_FILES.keys())
    for expected in expected_sql_files:
        if expected not in actual_sql_files:
            global_errors.append(f"Missing expected SQL script: {expected}")

    for file_name in expected_sql_files:
        dialect = EXPECTED_FILES[file_name]
        rep = validate_file(SQL_DIR / file_name, dialect)
        reports.append(rep)
        global_errors.extend(rep.errors)

    # Global table name uniqueness check (case-insensitive)
    seen_tables: Dict[str, Tuple[str, str]] = {}
    duplicate_tables: List[str] = []
    for rep in reports:
        for tbl in rep.tables:
            key = tbl.name.lower()
            if key in seen_tables:
                prev_file, prev_name = seen_tables[key]
                duplicate_tables.append(f"{tbl.name} ({rep.file_name} vs {prev_file}:{prev_name})")
                global_errors.append(
                    f"Duplicate CREATE TABLE detected: {tbl.name} in {rep.file_name} (already in {prev_file})"
                )
            else:
                seen_tables[key] = (rep.file_name, tbl.name)

    # Critical table completeness assertion
    missing_tables: List[str] = []
    for rep in reports:
        expected_set = EXPECTED_TABLES_BY_FILE.get(rep.file_name, set())
        actual_set = {t.name for t in rep.tables}
        missing = sorted(expected_set - actual_set)
        for m in missing:
            missing_tables.append(f"{rep.file_name}:{m}")
            global_errors.append(f"[{rep.file_name}] Missing critical table: {m}")

    dm8_stats = validate_dm8_rules(reports, global_errors)
    doris_stats = validate_doris_rules(reports, global_errors)

    total_statements = sum(r.statement_count for r in reports)
    total_tables = sum(len(r.tables) for r in reports)
    all_parens_ok = all(r.parens_balanced for r in reports)

    # Print structured validation summary report
    print("=" * 80)
    print("LingShu SQL DDL Static Validation Report")
    print("=" * 80)
    print(f"SQL Directory : {SQL_DIR}")
    print(f"Scripts Found : {len(actual_sql_files)} ({', '.join(actual_sql_files)})")
    print("-" * 80)
    print(
        f"{'Script':<35} {'Dialect':<7} {'Stmts':>5} {'Tables':>6} {'Indexes':>7} {'Comments':>8} {'Parens':<6} {'Status':<6}"
    )
    print("-" * 80)
    for rep in reports:
        status = "PASS" if not rep.errors else "FAIL"
        parens = "OK" if rep.parens_balanced else "ERR"
        print(
            f"{rep.file_name:<35} {rep.dialect:<7} {rep.statement_count:>5} "
            f"{len(rep.tables):>6} {len(rep.indexes):>7} {rep.comment_count:>8} {parens:<6} {status:<6}"
        )
    print("-" * 80)
    print("Summary Checks:")
    print(f"  1. Parentheses balance      : {'PASS' if all_parens_ok else 'FAIL'}")
    print(
        f"  2. Non-empty DDL statements : {'PASS' if total_statements > 0 and all(r.statement_count > 0 for r in reports) else 'FAIL'} "
        f"(total={total_statements})"
    )
    print(f"  3. Global table uniqueness  : {'PASS' if not duplicate_tables else 'FAIL'} (unique_tables={total_tables})")
    print(
        f"  4. DM8 TENANT_ID coverage   : {dm8_stats['dm8_tenant_tables']}/{dm8_stats['dm8_total_tables']} tables "
        f"(03_ext={dm8_stats['dm8_ext_tenant_coverage']}; global_scope={dm8_stats['dm8_global_exceptions']}; "
        f"dm8_indexes={dm8_stats['dm8_index_count']})"
    )
    print(
        f"  5. Doris DISTRIBUTED BY HASH: {doris_stats['doris_dist_hash_coverage']} tables "
        f"(models: {doris_stats['doris_key_models']}; inverted_indexes={doris_stats['doris_inverted_indexes']})"
    )
    print(
        f"  6. Critical table set       : {'PASS' if not missing_tables else 'FAIL'} "
        f"(expected={sum(len(s) for s in EXPECTED_TABLES_BY_FILE.values())}, actual={total_tables})"
    )
    print("-" * 80)

    if global_errors:
        print(f"OVERALL RESULT: FAIL ({len(global_errors)} error(s))")
        for err in global_errors:
            print(f"  - {err}")
        print("=" * 80)
        return 1

    print("OVERALL RESULT: PASS (0 errors)")
    print("=" * 80)
    return 0


if __name__ == "__main__":
    sys.exit(main())
