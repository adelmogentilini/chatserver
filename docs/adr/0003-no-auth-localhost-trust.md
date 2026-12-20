# No authentication, localhost trust

V1 authenticated with token-equals-identity Bearer headers. V2 has none: both services accept unauthenticated calls and are meant to be reachable only from the local machine. The GUI needs no login.

## Consequences

- Never expose either service beyond localhost without adding auth first; nothing else stands between a caller and the LLM spend.
- Revisit deliberately if this is ever deployed to a shared host.
