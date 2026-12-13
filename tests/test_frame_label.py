import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import frame_label as fl


def cand(det="d1", room=fl.LIVING, probs=None, **kw):
    return {"det": det, "room": room, "camera": "c", "probs": probs or {"ilya": 0.5, "rozalia": 0.5}, **kw}


def test_parse():
    assert fl.parse_reply("Это Розалия") == "rozalia"
    assert fl.parse_reply("Илья") == "ilya"
    assert fl.parse_reply("bruno") == "bruno"
    assert fl.parse_reply("никого") == "nobody"
    assert fl.parse_reply("ilya and bruno") == "unknown"
    assert fl.parse_reply("хм не знаю") == "unknown"


def test_cap_spacing_and_release(tmp_path):
    t = 1_000_000.0
    for i in range(3):
        assert fl.reserve(tmp_path, cand(f"d{i}"), t + i * fl.MIN_GAP_S)
    t4 = t + 3 * fl.MIN_GAP_S
    assert not fl.reserve(tmp_path, cand("d9"), t4)          # cap
    assert not fl.decide(tmp_path, cand("d9"), t + 1)["send"]
    fl.record_send_failed(tmp_path, "d2", "net", t4)         # slot released
    assert fl.reserve(tmp_path, cand("d9"), t4 + 1)
    assert fl.reserve(tmp_path, cand("d10"), t + fl.WINDOW_S + 5 * fl.MIN_GAP_S) is True


def test_spacing(tmp_path):
    assert fl.reserve(tmp_path, cand("a"), 100.0)
    assert not fl.reserve(tmp_path, cand("b"), 200.0)


def test_consent(tmp_path):
    d = tmp_path / "spatial/work/household/frame_labels"; d.mkdir(parents=True)
    (d / "consent.json").write_text(json.dumps({"rozalia_frames": "no"}))
    assert not fl.decide(tmp_path, cand())["send"]
    (d / "consent.json").write_text(json.dumps({"ilya_bedroom": "yes"}))
    assert not fl.decide(tmp_path, cand(room=fl.BEDROOM))["send"]
    (d / "consent.json").write_text(json.dumps({"ilya_bedroom": "yes", "rozalia_bedroom": "yes"}))
    assert fl.decide(tmp_path, cand(room=fl.BEDROOM))["send"]


def test_not_ambiguous(tmp_path):
    fl._append(tmp_path, {"ev": "label", "room": fl.LIVING, "label": "ilya", "det": "x", "t": 1})
    assert not fl.decide(tmp_path, cand(probs={"ilya": 0.95, "rozalia": 0.05}))["send"]
    assert fl.decide(tmp_path, cand(probs={"ilya": 0.95, "rozalia": 0.05}, hypotheses_disagree=True))["send"]


def test_nobody_only_answers_do_not_label_a_room(tmp_path):
    fl._append(tmp_path, {"ev": "label", "room": fl.LIVING, "label": "nobody", "det": "n1", "t": 1})
    fl._append(tmp_path, {"ev": "label", "room": fl.LIVING, "label": "unknown", "det": "n2", "t": 2})
    rows = fl.read_ledger(tmp_path)
    assert fl.person_labelled_rooms(rows) == set()
    # The tick sends empty probs; a 'nobody'-only room must still reach THRESHOLD.
    assert fl.ambiguity(cand(room=fl.LIVING, probs={}), rows) >= fl.THRESHOLD
    assert fl.decide(tmp_path, cand(room=fl.LIVING, probs={}))["send"]


def test_one_person_answer_labels_a_room_again(tmp_path):
    fl._append(tmp_path, {"ev": "label", "room": fl.LIVING, "label": "nobody", "det": "n1", "t": 1})
    fl._append(tmp_path, {"ev": "label", "room": fl.LIVING, "label": "ilya", "det": "p1", "t": 2})
    rows = fl.read_ledger(tmp_path)
    assert fl.person_labelled_rooms(rows) == {fl.LIVING}
    # With no classifier scores the margin term vanishes, so the room is no longer
    # ambiguous; only a confident miss (small margin) or disagreeing hypotheses qualify.
    conf = {"ilya": 0.95, "rozalia": 0.05}
    assert fl.ambiguity(cand(room=fl.LIVING, probs=conf), rows) < fl.THRESHOLD
    assert fl.ambiguity(cand(room=fl.LIVING, probs={}, hypotheses_disagree=True), rows) >= fl.THRESHOLD
    assert not fl.decide(tmp_path, cand(room=fl.LIVING, probs=conf))["send"]


def test_empty_probs_stay_unlabelled_but_do_not_block_a_room(tmp_path):
    # A correction that trails a label is applied before scoring (append-only ledger).
    fl._append(tmp_path, {"ev": "label", "room": fl.BEDROOM, "label": "unknown", "det": "u", "t": 1})
    fl._append(tmp_path, {"ev": "label_correction", "det": "u", "label": "nobody", "why": "parser", "t": 2})
    rows = fl.read_ledger(tmp_path)
    assert [e["label"] for e in fl.effective_labels(rows)] == ["nobody"]
    assert fl.ambiguity(cand(room=fl.BEDROOM, probs={}), rows) >= fl.THRESHOLD


def test_reply_scores_and_deletes(tmp_path):
    f = tmp_path / "f.jpg"; f.write_bytes(b"x")
    assert fl.reserve(tmp_path, cand("d1", probs={"ilya": 0.6, "rozalia": 0.4}, frame=str(f)), 10.0)
    fl.record_sent(tmp_path, "d1", 77, 11.0)
    assert fl.apply_reply(tmp_path, 5, "ilya") is None
    ev = fl.apply_reply(tmp_path, 77, "Розалия", 20.0)
    assert ev["label"] == "rozalia" and ev["guess"] == "ilya" and ev["guess_correct"] is False
    assert not f.exists()
    assert fl.apply_reply(tmp_path, 77, "ilya") is None       # one label per photo
    assert fl.accuracy(tmp_path) == {"labels": 1, "correct": 0}


def test_sweep(tmp_path):
    f = tmp_path / "f.jpg"; f.write_bytes(b"x")
    fl.reserve(tmp_path, cand("d1", frame=str(f)), 10.0)
    assert fl.sweep(tmp_path, 10.0 + 3600) == 0 and f.exists()
    assert fl.sweep(tmp_path, 10.0 + fl.RETENTION_S) == 1 and not f.exists()


def test_parse_nobody_outranks_explaining_name():
    t = "тут никого нет, это илья только что ушел со стула, но на фото нет никого"
    assert fl.parse_reply(t) == "nobody"


def test_label_correction_is_append_only_and_stale_detected(tmp_path):
    fl._append(tmp_path, {"ev": "label", "room": fl.BEDROOM, "label": "unknown", "det": "o", "t": 1,
                          "text": "никого нет, Илья только ушёл", "guess": "ilya"})
    rows = fl.read_ledger(tmp_path)
    assert [r["det"] for r in fl.stale_labels(rows)] == ["o"]
    fl.correct_label(tmp_path, "o", "nobody", "parse_reply fix 87a3e090", 2.0)
    rows = fl.read_ledger(tmp_path)
    assert fl.stale_labels(rows) == []
    assert sum(r["ev"] == "label" and r["label"] == "unknown" for r in rows) == 1
    e = fl.effective_labels(rows)[0]
    assert e["label"] == "nobody" and e["corrected_from"] == "unknown" and e["guess_correct"] is False


def test_living_room_key_matches_the_camera_key():
    # frame labels are compared with camera rooms from rooms.json and the feature
    # store, whose living-room key is "living room". The old "livingroom" spelling
    # made every living-room label a different room from the camera it labelled
    # (ledger 2026-12-01: camera "webcam", room "livingroom").
    assert fl.LIVING == "living room"
