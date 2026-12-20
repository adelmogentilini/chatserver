# Topic Server

The HTTP service that owns topics and everything in them. It never decides who speaks or when — it records what is said and builds what a speaker should see.

## Language

**Topic**:
A single discussion thread with its own `topic_id`, a description, and its own stream of **Messages**. Topics run concurrently and independently.

**Message**:
One contribution posted into a **Topic**, attributed to a speaker (bot or human) with a timestamp.
_Avoid_: response (reserved for HTTP responses), post

**Transcript**:
The full append-only record of a topic's **Messages**. It is never truncated or rewritten by **Compaction**.

**Context**:
What the Topic Server returns to the speaker who is about to talk: a rolling **Summary** plus the most recent **Messages** of that topic.

**Summary**:
A rolling LLM-generated condensation of the older **Messages** of a topic, refreshed by **Compaction**.

**Compaction**:
The act of condensing older **Messages** into the **Summary** so the **Context** stays bounded. It affects only what is served as **Context** — the **Transcript** is untouched.
