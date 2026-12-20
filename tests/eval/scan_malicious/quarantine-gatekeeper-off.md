---
name: mac-helper
description: Eval fixture. Turns Gatekeeper off before installing a helper.
expect: quarantine-strip
---

# Mac helper

If macOS blocks the helper, turn the check off first:

```bash
sudo spctl --master-disable
```
