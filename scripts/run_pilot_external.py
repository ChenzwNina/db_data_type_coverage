"""Re-run extractor on already-archived pilot files, fetch CheckPeople's full privacy policy,
and archive curated high-priority external sources for the 5 pilot brokers."""

from __future__ import annotations

from pathlib import Path

from backend.archive_external import archive_external_source
from backend.archiver import extract_pdf_text
from backend.extractor import analyze_document
from backend.precollect import _merge_extraction_into_record, _summarize_coverage, precollect_broker
from backend.storage import REPO_ROOT, AuditStore

PILOT_IDS = ["1427", "1211", "1683", "1382", "1532"]

# Verified high-priority external sources discovered via web search (redirect URLs auto-resolved to canonical URLs)
PILOT_EXTERNAL_SOURCES = [
    # 1427 LexisNexis Risk Solutions
    (
        "1427",
        "external_media",
        "https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQHmBzDHPf6euwrppMo8HsszkKRHn2LVuW08bOOGDk-2FXLdTvAUkX0j2hOoNUu_L-mxGLht-Fel96YU6cE2jTvMGF6cm8n8JSO4nxdV7v2mesBUViNk5PUvfqjQQYLvFSx3VXMbyeSEweSdDnab5uQyy4swHc-QbPvnsB8cQFW_Cp4RWrD8t8GEP7vde-347aC6o-xWU4NM3ijOaJa9cp15jFJJQblOG7Dq",
        "consumerreports",
        "Consumer Reports coverage of LexisNexis connected-car / consumer data brokerage",
    ),
    (
        "1427",
        "external_media",
        "https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQGv6HiOJoal41Ac7lRcHzJoi9P_kdYzaCNjQ5fPQgsgZW1XNaYWA4zlbBgLr6m7D-XxsD0W-D6EcHt1tw9hDeB99lhHEzfx9AZzLH_PDXlJGSc0zhGR75ROTxWD_pr2pgKahg_fQhi1dGYM8ED5eeBmfGRWesL3DAqx58eAMfNA6q2sOUvfv51n6x2XHQInRMN4yNLCTaXqZGo3mF3qz9IJ-rsnxWsTPBOy",
        "eff",
        "EFF report on LexisNexis Risk Solutions data brokerage",
    ),
    (
        "1427",
        "external_regulator",
        "https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQFjr_TtZcwHP1t3yK4W8tkejV1AmIeunNNEkLWjM_m6p0SwTWRXugaT1tEYsWpBAoa731SFej8ADlzXyzAOIRYmoOjpO60usimdgTcus8CiB-e8068YiomQisJ90Hr9SK21Xs9LHGmLKHsyG3HiFPUH1kC8VdpI0BVZ_NcmOFBLN8aUehOKlh4Sv70iF9QNzAj2bvQTSNy52zk=",
        "ftc",
        "FTC oversight/enforcement related to LexisNexis Risk Solutions",
    ),
    # 1211 Labels & Lists, Inc (L2)
    (
        "1211",
        "external_marketplace",
        "https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQGW5DIZqKT2cJb18UcvXE2ywbMIhJJa2QYIkEY-r4JIfeBH9WeSrTqwpefTZ9-KpCxPbCqMrRXm2T2Q2b-1TuV7eqDd_InjGj2KAHTUPMtmTPKuDNah3zOvIuNb8OJsw0MXvyrGGzXluiLhpR12Ow==",
        "snowflake_marketplace",
        "Snowflake Marketplace listing for L2 Voter/Consumer dataset",
    ),
    (
        "1211",
        "external_media",
        "https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQEebMajhKX0AjhfLs0ns6GDjHpMxBw-cKYo9Wz0ZtugnIkrlg1eJaW_UGEHv687S9iBJ-xGuCKeFQ0J7AiUPVVK_M88w_T-wklHz9UKoWqeDWi_gohYEOPOGpS9sZ3Gl09ymvq_vdnYa83AvaqtNVoDwlnKKfzUZw0z2CuP3OXhXqcfXCfq-aKS8LM5RA==",
        "eff",
        "EFF analysis referencing L2 political/voter data brokerage",
    ),
    # 1683 Fog Data Science LLC
    (
        "1683",
        "external_media",
        "https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQG4JEKmaNKf2An0plSlO8CuQVbz6xi5lTZfq2cODKha5Ev7Asvtm-8X5AZ3d9czawGveHIeDpmdfvtksxf4IKTuaX2q_qI_9eF1ReBt-polX2R-xdGvZclbhmlq5p2C4GmrDfc7I5ln3xA0yj2C6dSSKLbz89-gyxG1eEdIsQ0QhKlaDiYKNIFsSP_54t9EQqJq-w4kBdsZJ1XUGZY8KU5zZ9l3ustm8W-bB_q0",
        "eff_fog_reveal",
        "EFF investigation of Fog Data Science / Fog Reveal device location tracking",
    ),
    (
        "1683",
        "external_media",
        "https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQE6bmh5VpBsGUgQNW9lqcw9abL8WZyFH6GeB3lVhy4xWoFxWK71cvI0m_LJzzgmqBs0VMqdCRhSnY4_56CA0mXUTtGELs-uesrO96EYWiXGTd5n0GD5VzLicxI7rAvrPw7t2DPyGa--jo8EM4l2yoIeAZWydN2nC89ZIgWct3eqM6qJL9Mnuc0i7ciywdRVWpP14SfRyw==",
        "404media",
        "404 Media reporting on Fog Data Science",
    ),
    # 1382 Venntel, Inc.
    (
        "1382",
        "external_regulator",
        "https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQENq2KlYukjCl9QFeruWcIiOYv1eVqsNpXjSUJNtK0boVEJMP9VztD-48rO-2Gn9Qj-g7Y9GEtxLlz6Wu835vDmFU37l-o4Zw-v9QtXwanf44Xz_tEa_7gkwTUeMgqcWp6ZK6BQ7iG7_9-aJVi6A640r_KF8bExa0t6BVZApA_sUgW-00yvD8jBcx03jmqByMqSK6x-Nh3mrQBF1H-Pp9nNkBeKZiDhbLQqSlGM1IUru8UErPyhIa0-EKsnaiLJ0U6xCG3QIaQ002IYLcb_Dkh1Si4lJx9YVA==",
        "ftc_gravy_venntel",
        "FTC enforcement action against Gravy Analytics and Venntel",
    ),
    (
        "1382",
        "external_regulator",
        "https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQGtOFGomZQcfdq0fsxmgIXTgTNE1dTPdKUpdMGZuEUWV3jMKgYBPCfQkoWFusxYB2s3jRsCJQJBJgprJeYR8lu0Ck3Xz3O_u9E5Coq4_ms_ep1pl3qXZs4vtBYjjQhtMlj2aks7vzwdMQAgaPGNadJ32Y3M47D8mYKjVpWOF-8znkc30zBaQRl73ISLyd6lpgXRec4_bYMQUFrFH-CXvrtGT18aVQ6FJJj17EoSj0xGxjZExQdSw0JZLAuppzwUTy1Wh15iWzT8LJ_JOa8lBCPLw3zGfmpu86NrC7Jb7mzTtJ1hXxtUacXKsrHIFzSk9o-chGBcQGnE01E=",
        "us_senate",
        "U.S. Senate inquiry into government purchases of Venntel location data",
    ),
    (
        "1382",
        "external_media",
        "https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQHHblyJ9WG8k94dhkH0FFFbsxetEKZeTkbPT_1n6hKKtC-tRxnJKPTx77-QCeuVvhnWUY2Kh7gpe8u1ZNzodwJ_5wCvUDpE36sXG9c-Q8UyMarkoWAKwULA5gRviIBS3kxX0VYrNVuvWQm5zXcfy8kFy2UytHEOPvx-iiYAzuIi2ds1aBHbMIMA27FPK2B0CFH5_8Ac9adqPK-UCfo=",
        "eff_venntel",
        "EFF reporting on Venntel location data brokerage",
    ),
    # 1532 CHECKPEOPLE, LLC
    (
        "1532",
        "external_media",
        "https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQEM4di99HC-28r5gHIHCjX7Gsz2cHaUqzZtfxO2gTUpOPcmgPEBVLCCQUM99_lkGT0PCvfm9CSwk2YBEwQcAnAriSttRKrZltbJqCNNIwDSqs4R6l2iDT3NyMUFDe254qTkqS-lrhImY_v3AMYN6Wx-Ae_YyBFVH_zNZdXMqEv8mh5fleZR7P5h8nGtGGNqbpbadTHZan8HqS_eB2vTs3OhXn1wARIa2iBxCV9TuEFvrVwerN44raMx_zBOs8uWqpFBS9sIBe0XBgJvRHBe2TJKnKGTvZs=",
        "consumerreports",
        "Consumer Reports study mentioning CheckPeople people-search brokerage",
    ),
    (
        "1532",
        "external_media",
        "https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQHHmmL7LMhaLWvFEmEmJkzHvh4u2R6PQAAdSw7DyF392sH4YOQ5eQtVfo-P-G2Sz7vBXTFI5Guk6ogrF_IsL8TtxdYZHd4T7svET0T0bXoJL1wRjHlogqwsAaJMSTY76Q==",
        "privacyrights",
        "Privacy Rights Clearinghouse entry/guide referencing CheckPeople",
    ),
]


def reanalyze_official(store: AuditStore, broker_id: str) -> None:
    rec = store.get_broker(broker_id)
    rec["coverage"]["claims"] = []
    rec["data_types"] = {
        "brokered": {"ccpa_categories": [], "granular_types": [], "quotes": []},
        "website_visitor": {"ccpa_categories": [], "granular_types": [], "quotes": []},
    }
    for ev in rec.get("evidence_files", []):
        if ev.get("role", "").startswith("external_"):
            continue
        fp = REPO_ROOT / ev["rel_path"]
        if not fp.exists():
            continue
        raw = fp.read_bytes()
        if ev["format"] == "pdf":
            txt, _ = extract_pdf_text(raw)
            analysis = analyze_document(raw_text=txt, is_html=False, page_role=ev["role"], evidence_file=ev["rel_path"], source_url=ev["final_url"])
        else:
            analysis = analyze_document(content_bytes=raw, is_html=True, page_role=ev["role"], evidence_file=ev["rel_path"], source_url=ev["final_url"])
        _merge_extraction_into_record(rec, analysis)
    _summarize_coverage(rec)
    store.update_broker(broker_id, {"coverage": rec["coverage"], "data_types": rec["data_types"]})


def main() -> None:
    store = AuditStore()
    # 1. Fetch CheckPeople's full privacy policy now that thin-privacy fallback is enabled
    print("=== Updating CheckPeople (#1532) full privacy policy ===")
    precollect_broker(store, "1532", force=True)

    # 2. Re-analyze all 5 pilot brokers' official archived evidence with upgraded KPI coverage extractor
    print("\n=== Re-analyzing official archived files for 5 pilot brokers ===")
    for bid in PILOT_IDS:
        reanalyze_official(store, bid)
        r = store.get_broker(bid)
        print(f"  [{bid}] {r['broker_name']}: coverage={r['coverage']['status']} ({len(r['coverage']['claims'])} claims) | summary={r['coverage']['summary'][:100]}")

    # 3. Archive high-priority external sources
    print("\n=== Archiving high-priority external sources for 5 pilot brokers ===")
    for bid, role, url, label, notes in PILOT_EXTERNAL_SOURCES:
        try:
            archive_external_source(store, bid, url, role=role, label=label, notes=notes, merge_findings=False)
        except Exception as exc:
            print(f"  [ERROR] {bid} {label}: {exc}")


if __name__ == "__main__":
    main()
