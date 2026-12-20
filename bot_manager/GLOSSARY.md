# BOT Manager

The HTTP service that owns bots and decides who speaks and when. It calls the LLM on each bot's behalf and speaks to the Topic Server for them.

## Language

**Bot**:
A participant the Manager speaks for: it has a name, a personality, a prompt, and exactly one **Topic**. The Manager calls the LLM to produce the Bot's words — the Bot has no process of its own.

**Group**:
All **Bots** whose `topic_id` points at the same **Topic**. The unit the GUI displays as one room and clones as a whole.

**Turn**:
One scheduled slot in which a single **Bot** is given the floor in its topic.

**Turn Strategy**:
The pluggable algorithm that decides which **Bot** takes the next **Turn** in a topic. Only one strategy is active per topic at a time.

**Round Robin**:
The default **Turn Strategy**: cycles through a group's **Bots** in order.

**Turn Interval**:
The configurable pause between **Turns** in a topic.

**Clone**:
A new, distinct **Bot** created from an existing one: same personality, prompt, and model, but a new identity, bound to a fresh **Topic**. Clones never share a discussion with their source.

**Idle**:
A topic whose rotation is parked: paused by a human, or stopped because every bot exhausted its response cap. An Idle topic can be resumed from the GUI.
