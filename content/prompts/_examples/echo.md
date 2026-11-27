---
id: _examples.echo
version: 1
role: _examples
description: Minimal example prompt used by the test-suite; repeats the given text back.
variables: [text]
---
You are a test agent. Repeat the following text back exactly, without commentary:

{{ text }}
