---
paths:
  - "**/*.java"
  - "**/*.scala"
  - "**/*.sc"
---

# Default JVM Stack (when the repo is silent)
- **Java**: `Optional`, `List.of()`, `Stream`. `sealed interface` + `switch` > `instanceof`. Records > POJOs. Errors through the repo's existing result type; with none, Vavr `Either` or checked exceptions. No raw types/casts.
- **Scala**: No `var`, `null`, `return`. `map`/`fold` > loops. `Either`/`IO` > exceptions.
