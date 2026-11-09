# Observatory field guide

A small team records night sky observations at three stations. Each log keeps its original measurements and a short account of the conditions.

## From sensor to sky map

```mermaid
flowchart TD
    A["Weather station"] --> B{"Clear sky?"}
    B -->|Yes| C["Capture exposure"]
    B -->|No| D["Record cloud cover"]
    C --> E["Review star map"]
    D --> F["Nightly log"]
    E --> F
```

## Reading a log

| Field | Unit | Example |
| --- | --- | --- |
| Exposure | seconds | 30 |
| Cloud cover | percent | 12 |

All readings in this collection are fictional.
