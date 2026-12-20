# Glossary Map

## Contexts

- [Topic Server](./topic_server/GLOSSARY.md): owns topics, their transcripts, and the context each bot receives
- [BOT Manager](./bot_manager/GLOSSARY.md): owns bots, decides who speaks and when, calls the LLM on their behalf

## Relationships

- **BOT Manager → Topic Server**: the Manager posts **Messages** into topics and fetches each topic's **Context** over REST
- Shared identifiers: `topic_id`, bot name
