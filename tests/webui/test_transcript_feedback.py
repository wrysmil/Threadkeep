from threadkeep.webui.transcript import replay_transcript_to_ui_messages, turn_skill_names


def test_feedback_event_marks_assistant_message() -> None:
    trace_id = "a" * 32
    lines = [
        {"event": "user", "text": "hi", "turn_id": "t1", "turn_phase": "user", "turn_seq": 1},
        {
            "event": "stream_end",
            "text": "answer",
            "turn_id": "t1",
            "turn_phase": "answer",
            "turn_seq": 2,
            "trace_id": trace_id,
        },
        {
            "event": "feedback",
            "turn_id": "t1",
            "trace_id": trace_id,
            "helpful": True,
        },
    ]

    messages = replay_transcript_to_ui_messages(lines)
    assistant = [m for m in messages if m["role"] == "assistant"][-1]

    assert assistant["traceId"] == trace_id
    assert assistant["feedback"] == "up"


def test_latest_feedback_wins() -> None:
    trace_id = "b" * 32
    lines = [
        {"event": "user", "text": "hi", "turn_id": "t2", "turn_phase": "user", "turn_seq": 1},
        {
            "event": "message",
            "text": "answer",
            "turn_id": "t2",
            "turn_phase": "answer",
            "turn_seq": 2,
            "trace_id": trace_id,
        },
        {"event": "feedback", "turn_id": "t2", "trace_id": trace_id, "helpful": True},
        {"event": "feedback", "turn_id": "t2", "trace_id": trace_id, "helpful": False},
    ]

    messages = replay_transcript_to_ui_messages(lines)
    assistant = [m for m in messages if m["role"] == "assistant"][-1]

    assert assistant["feedback"] == "down"


def test_turn_skill_names_collects_skill_reads() -> None:
    lines = [
        {
            "event": "tool",
            "turn_id": "t3",
            "tool_events": [
                {
                    "phase": "start",
                    "name": "read_file",
                    "arguments": {"path": "/w/skills/demo-skill/SKILL.md"},
                },
                {
                    "phase": "start",
                    "name": "read_file",
                    "arguments": {"path": "/w/notes.md"},
                },
            ],
        },
        {
            "event": "tool",
            "turn_id": "t3",
            "tool_events": [
                {
                    "phase": "end",
                    "name": "read_file",
                    "arguments": {"path": "/w/skills/demo-skill/SKILL.md"},
                },
                {
                    "phase": "start",
                    "name": "read_file",
                    "arguments": '{"path": "/w/skills/review-skill/SKILL.md"}',
                },
            ],
        },
        {"event": "tool", "turn_id": "t4", "tool_events": [{"phase": "start", "name": "shell"}]},
    ]

    assert turn_skill_names(lines) == {"t3": ["demo-skill", "review-skill"]}
