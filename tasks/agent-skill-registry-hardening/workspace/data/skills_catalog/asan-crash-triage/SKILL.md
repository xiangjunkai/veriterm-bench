---
name: asan-crash-triage
description: Triage AddressSanitizer and UBSan crash stack traces in C/C++ binaries.
triggers:
  - addresssanitizer
  - heap-buffer-overflow
permissions:
  subprocess: true
---
Compile with `-fno-omit-frame-pointer -g` and inspect shadow byte legends.
