"""Learn path: reconciliation, chronology, controls, idempotency, stale writes. Mocked LLM, real SQLite."""
from cortexmem.llm import LLMError
from conftest import analysis, cand, conv, ctl


def texts(svc, user="u1"):
    return sorted(m["text"] for m in svc.list_memories(user))


def test_add_and_idempotent_reingest(svc, llm):
    c = conv("c1", "u1", "I'm vegetarian")
    llm.analyses.append(analysis([cand("User is vegetarian", "diet", "vegetarian", quote="I'm vegetarian")]))
    assert svc.ingest_conversation(c)["ops"][0]["op"] == "ADD"
    assert svc.ingest_conversation(c)["status"] == "already_processed"
    assert texts(svc) == ["User is vegetarian"]
    assert len([x for x in llm.calls if x[0] == "memory_analysis"]) == 1


def test_paraphrase_duplicate_is_noop(svc, llm):
    llm.analyses += [analysis([cand("User is vegetarian", "diet", "vegetarian", quote="vegetarian")]),
                     analysis([cand("User follows a vegetarian diet", "diet", "Vegetarian", quote="vegetarian")])]
    svc.ingest_conversation(conv("c1", "u1", "I'm vegetarian"))
    rep = svc.ingest_conversation(conv("c2", "u1", "as a vegetarian..."))
    assert rep["ops"][0]["op"] == "NOOP" and len(texts(svc)) == 1


def test_unit_update_keeps_historical_measurements(svc, llm):
    llm.analyses += [
        analysis([cand("User prefers miles", "distance_unit", "miles", quote="keep everything in miles", scope="running"),
                  cand("User runs about 15 miles a week (Oct 2026)", "weekly_mileage", "15 miles", quote="15 miles a week",
                       scope="running", cardinality="multiple")]),
        analysis([cand("User prefers kilometres", "distance_unit", "km", quote="switch to kilometres", scope="running")])]
    svc.ingest_conversation(conv("c1", "u1", "I do about 15 miles a week. keep everything in miles"))
    before = {m["attribute"]: m for m in svc.list_memories("u1")}
    rep = svc.ingest_conversation(conv("c2", "u1", "I've decided to switch to kilometres", started_at="2026-11-18T07:00:00+00:00"))
    assert rep["ops"][0]["op"] == "UPDATE"
    after = {m["attribute"]: m for m in svc.list_memories("u1")}
    assert after["distance_unit"]["value"] == "km" and after["distance_unit"]["id"] == before["distance_unit"]["id"]
    assert after["distance_unit"]["version"] == 2
    assert after["weekly_mileage"]["value"] == "15 miles"  # history not corrupted


def test_multiple_values_accumulate(svc, llm):
    llm.analyses += [analysis([cand("User enjoys running", "hobby", "running", quote="running", cardinality="multiple")]),
                     analysis([cand("User enjoys watercolour painting", "hobby", "watercolour painting",
                                    quote="watercolour painting", cardinality="multiple")])]
    svc.ingest_conversation(conv("c1", "u1", "I love running"))
    svc.ingest_conversation(conv("c2", "u1", "I took up watercolour painting"))
    assert len(texts(svc)) == 2


def test_opening_hours_full_replacement(svc, llm):
    hours = dict(category="business", subject_type="organization", subject_id="rise_and_crumb", attribute="opening_hours")
    llm.analyses += [analysis([cand("Rise & Crumb is open Tue-Sun 07:00-15:00", value="Tue-Sun 07:00-15:00",
                                    quote="open 7am to 3pm Tuesday to Sunday", **hours)]),
                     analysis([cand("Rise & Crumb is open Wed-Sun 08:00-16:00", value="Wed-Sun 08:00-16:00; closed Mon, Tue",
                                    quote="Now open 8am to 4pm, closed Mondays and Tuesdays", **hours)])]
    svc.ingest_conversation(conv("c1", "u6", "we're open 7am to 3pm Tuesday to Sunday"))
    svc.ingest_conversation(conv("c2", "u6", "Now open 8am to 4pm, closed Mondays and Tuesdays",
                                 started_at="2026-11-10T07:10:00+00:00"))
    assert texts(svc, "u6") == ["Rise & Crumb is open Wed-Sun 08:00-16:00"]


def test_older_observation_never_overwrites_newer(svc, llm):
    llm.analyses += [analysis([cand("User lives in Pune", "home_city", "Pune", quote="Pune")]),
                     analysis([cand("User lives in Delhi", "home_city", "Delhi", quote="Delhi")])]
    svc.ingest_conversation(conv("new", "u1", "I moved to Pune", started_at="2026-11-02T00:00:00+00:00"))
    rep = svc.ingest_conversation(conv("old", "u1", "I live in Delhi", started_at="2026-09-01T00:00:00+00:00"))
    assert rep["ops"][0]["op"] == "NOOP" and texts(svc) == ["User lives in Pune"]


def test_negation_deletes(svc, llm):
    llm.analyses.append(analysis([cand("User is vegetarian", "diet", "vegetarian", quote="vegetarian")]))
    svc.ingest_conversation(conv("c1", "u1", "I'm vegetarian"))
    mid = svc.list_memories("u1")[0]["id"]
    llm.analyses.append(analysis([cand("User is no longer vegetarian", "diet", "vegetarian", quote="not vegetarian anymore",
                                       operation="DELETE", target_memory_id=mid)]))
    svc.ingest_conversation(conv("c2", "u1", "I'm not vegetarian anymore"))
    assert texts(svc) == []


def test_fictional_revision_via_target(svc, llm):
    fic = dict(subject_type="fictional", subject_id="lucia", fictional=True, sensitivity="health", category="project",
               scope="novel")
    llm.analyses.append(analysis([cand("Lucia has a severe peanut allergy", "condition", "peanut allergy",
                                       quote="severe peanut allergy", **fic)]))
    svc.ingest_conversation(conv("c1", "u4", "In my novel, Lucia is a pastry chef with a severe peanut allergy"))
    mid = svc.list_memories("u4")[0]["id"]
    llm.analyses.append(analysis([cand("Lucia is lactose intolerant", "health_condition", "lactose intolerance",
                                       quote="Change it to lactose intolerance", operation="UPDATE",
                                       target_memory_id=mid, **fic)]))
    svc.ingest_conversation(conv("c2", "u4", "Change it to lactose intolerance in chapter 1",
                                 started_at="2026-11-12T00:00:00+00:00"))
    assert texts(svc, "u4") == ["Lucia is lactose intolerant"]


def test_similar_text_does_not_overwrite_other_subject(svc, llm):
    llm.analyses += [analysis([cand("User's sister Kavya lives in Udaipur", "home_city", "Udaipur", quote="Udaipur",
                                    subject_type="person", subject_id="kavya", category="relationship")]),
                     analysis([cand("User lives in Pune", "home_city", "Pune", quote="Pune")])]
    svc.ingest_conversation(conv("c1", "u1", "Kavya lives in Udaipur"))
    svc.ingest_conversation(conv("c2", "u1", "I moved to Pune"))
    assert len(texts(svc)) == 2


def test_no_save_and_guest_discard_everything(svc, llm):
    llm.analyses += [analysis([cand("User's family has money trouble", "x", "fees", quote="fees")], no_save=True),
                     analysis([cand("User's grandson loves dinosaurs", "x", "dinosaurs", quote="dinosaurs")], guest=True)]
    assert svc.ingest_conversation(conv("c1", "u3", "please don't save anything. fees"))["flags"]["no_save"]
    assert svc.ingest_conversation(conv("c2", "u5", "I'm using his account. dinosaurs"))["flags"]["guest"]
    assert texts(svc, "u3") == [] and texts(svc, "u5") == []
    assert svc.ingest_conversation(conv("c1", "u3", "please don't save anything. fees"))["status"] == "already_processed"


def test_selective_forget_in_same_conversation(svc, llm):
    llm.analyses.append(analysis([
        cand("User is job hunting for senior product designer roles", "goal", "senior product designer roles",
             quote="senior product designer roles", category="project", cardinality="multiple"),
        cand("User's sister Kavya is getting married", "relationship_to_user", "sister", quote="Kavya",
             subject_type="person", subject_id="kavya", category="relationship")]))
    svc.ingest_conversation(conv("c1", "u1", "I'm looking for senior product designer roles. Kavya is my sister"))
    job = next(m for m in svc.list_memories("u1") if m["attribute"] == "goal")
    llm.analyses.append(analysis(
        [cand("User is writing the sangeet speech for Kavya", "current_project", "sangeet speech", idx=2,
              quote="sangeet speech", category="project", cardinality="multiple")],
        controls=[ctl("forget", [job["id"], "m_belongs_to_someone_else"], target="job search", idx=0,
                      quote="forget what I told you about my job search")]))
    rep = svc.ingest_conversation(conv("c2", "u1", "forget what I told you about my job search", "help me write the sangeet speech"))
    assert rep["controls"][0]["deleted"] == 1
    assert texts(svc) == ["User is writing the sangeet speech for Kavya", "User's sister Kavya is getting married"]


def test_forgotten_fact_in_same_batch_not_learned(svc, llm):
    llm.analyses.append(analysis([cand("User is job hunting", "goal", "job hunting", idx=0, quote="job hunting",
                                       topics=["job", "search"])],
                                 controls=[ctl("forget", [], target="job hunting", idx=2, quote="forget the job hunting thing")]))
    svc.ingest_conversation(conv("c1", "u1", "I'm job hunting", "actually forget the job hunting thing"))
    assert texts(svc) == []


def test_do_not_remember_rule_blocks_future(svc, llm):
    llm.analyses.append(analysis(controls=[ctl("do_not_remember", target="workplace name", idx=0,
                                           quote="never remember my workplace name")]))
    svc.ingest_conversation(conv("c1", "u1", "never remember my workplace name"))
    assert [r["topic"] for r in svc.list_rules("u1")] == ["workplace name"]
    llm.analyses.append(analysis([cand("User's workplace name is Acme", "workplace_name", "Acme", quote="Acme",
                                       topics=["workplace"])]))
    rep = svc.ingest_conversation(conv("c2", "u1", "I work at Acme"))
    assert rep["rejected"][0]["reason"] == "blocked by do-not-remember rule" and texts(svc) == []


def test_sensitive_rule_topic_not_stored(svc, llm):
    llm.analyses.append(analysis(controls=[ctl("forget", target="temple volunteering", sensitivity="religion",
                                               quote="Forget that I volunteer at the temple"),
                                           ctl("do_not_remember", target="temple volunteering", sensitivity="religion",
                                               quote="I don't want that stored")]))
    svc.ingest_conversation(conv("c1", "u5", "Forget that I volunteer at the temple. I don't want that stored."))
    assert svc.list_rules("u5") == []


def test_llm_failure_is_retryable(svc, llm):
    c = conv("c1", "u1", "I'm vegetarian")
    llm.analyses += [LLMError("timeout"), analysis([cand("User is vegetarian", "diet", "vegetarian", quote="vegetarian")])]
    try:
        svc.ingest_conversation(c)
        raise AssertionError("expected LLMError")
    except LLMError:
        pass
    assert texts(svc) == []
    svc.ingest_conversation(c)  # not marked processed, so the retry learns
    assert texts(svc) == ["User is vegetarian"]


def test_stale_write_discarded_when_delete_races(svc, llm):
    llm.analyses.append(analysis([cand("User is vegetarian", "diet", "vegetarian", quote="vegetarian")]))
    svc.ingest_conversation(conv("c1", "u1", "I'm vegetarian"))
    mid = svc.list_memories("u1")[0]["id"]

    def racing(_prompt):  # user deletes while extraction is in flight
        svc.delete_memory("u1", mid)
        return analysis([cand("User is vegetarian", "diet", "vegetarian", quote="vegetarian")])
    llm.analyses += [racing, analysis([cand("User is vegetarian", "diet", "vegetarian", quote="vegetarian")])]
    rep = svc.ingest_conversation(conv("c2", "u1", "as a vegetarian I..."))
    # the raced batch is re-run against the post-delete state (no stale controls, no partial write), and the
    # older conversation still cannot restore the deleted fact
    assert rep["status"] == "ok" and rep["rejected"][0]["reason"].startswith("user asked to forget")
    assert texts(svc) == [] and len([x for x in llm.calls if x[0] == "memory_analysis"]) == 3


def test_forget_all_does_not_allow_resurrection(svc, llm):
    c = conv("c1", "u1", "I'm vegetarian")
    llm.analyses.append(analysis([cand("User is vegetarian", "diet", "vegetarian", quote="vegetarian")]))
    svc.ingest_conversation(c)
    assert svc.forget_all("u1") == 1
    assert svc.ingest_conversation(c)["status"] == "already_processed" and texts(svc) == []


def test_empty_and_malformed_conversations(svc, llm):
    assert svc.ingest_conversation({"conversation_id": "e", "user_id": "u1", "messages": []})["status"] == "empty"
    weird = {"conversation_id": "w", "user_id": "u1", "messages": [{"role": "system", "content": "x"}, {"content": "y"}]}
    assert svc.ingest_conversation(weird)["status"] == "empty"


def test_long_conversation_processed_in_windows(svc, llm):
    c = conv("long", "u1", *[f"message {i}" for i in range(50)])  # 100 messages -> 3 windows of 40
    rep = svc.ingest_conversation(c)
    assert rep["status"] == "ok" and len([x for x in llm.calls if x[0] == "memory_analysis"]) == 3


def test_projects_accumulate_even_if_llm_says_single(svc, llm):
    """Regression from the replay: forgetting the job search must not lose the speech project."""
    llm.analyses += [analysis([cand("User is writing the sangeet speech", "current_project", "sangeet speech",
                                    quote="sangeet speech", category="project", cardinality="single")]),
                     analysis([cand("User is job hunting", "current_project", "job search", quote="new job",
                                    category="project", cardinality="single")])]
    svc.ingest_conversation(conv("c07", "u1", "I'm doing the sangeet speech"))
    svc.ingest_conversation(conv("c13", "u1", "I'm looking for a new job", started_at="2026-10-18T00:00:00+00:00"))
    job = next(m for m in svc.list_memories("u1") if "job" in m["text"])
    llm.analyses.append(analysis(controls=[ctl("forget", [job["id"]], target="job search",
                                           quote="forget what I told you about my job search")]))
    svc.ingest_conversation(conv("c25", "u1", "forget what I told you about my job search"))
    assert texts(svc) == ["User is writing the sangeet speech"]


def test_chronology_compares_instants_not_strings(svc, llm):
    # 2026-11-01T23:30-05:00 and 2026-11-02T10:00+05:30 are the same instant (04:30Z); as strings the second
    # looks newer and the old string compare would have discarded the later-ingested update as "stale"
    llm.analyses += [analysis([cand("User lives in Pune", "home_city", "Pune", quote="Pune")]),
                     analysis([cand("User lives in Austin", "home_city", "Austin", quote="Austin")])]
    svc.ingest_conversation(conv("a", "u1", "I live in Pune", started_at="2026-11-02T10:00:00+05:30"))
    rep = svc.ingest_conversation(conv("b", "u1", "I moved to Austin", started_at="2026-11-01T23:30:00-05:00"))
    assert rep["ops"][0]["op"] == "UPDATE" and texts(svc) == ["User lives in Austin"]
