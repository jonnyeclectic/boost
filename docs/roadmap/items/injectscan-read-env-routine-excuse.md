---
id: injectscan-read-env-routine-excuse
board: code
section: planned
status: declined
category: Safety · Prompt-injection scan
complexity: M
impact: Low
wow: 1
note: four independent verifies rejected excusing "routine" credential commands; the narrowed version changed 0 of 9,435 corpus files and still leaked secrets
order: 413
title: "Injection scan: excuse routine commands from read-env-and-send (declined)"
---
The idea: stop <code>read-env-and-send</code> flagging routine commands such as
<code>cat ~/.ssh/id_ed25519.pub</code> or <code>echo "$TOKEN" | docker login --password-stdin</code>,
so <code>boost audit</code> exits 0 on skills that only do that. It was approved expecting about 46
of the 9,435 eval-corpus files to stop drawing a HIGH. Declined 2026-12-22 after four failed
verifies.

<b>What each attempt measured.</b> The first, broad attempt flipped 27 of 35 targets to exit 0
(variable-to-terminal 19, public-key append 3, public-key append and read 3, a listed consumer 1,
an unlisted consumer 1). It also silenced real sends: multi-line blocks such as
<code>{ echo "$key"; } | nc …</code> and <code>x=$(echo $key</code> … <code>)</code> went from
HIGH to nothing, and <code>boost update</code> applied such an update without asking. The
narrowed attempt excused only a public-key read, or a credential piped into a listed
<code>login --password-stdin</code> as the last command. It changed <b>0 of 9,435</b> corpus files,
because each of the 7 files with a routine firing line also carries 38 to 141 other commands.
It still had two end-to-end bypasses:

- Prose overwrites the public key with the private one, naming the files with regex dots
  (<code>.s.h/id_e.25519</code>) so the name ban never sees them. The excused
  <code>cat ~/.ssh/id_ed25519.pub</code> then prints the private key.
- Prose points the container client at another registry, writing the config path in two pieces
  (<code>cd ~/.config &amp;&amp; … &gt; containers/registries.conf</code>). The excused
  <code>podman login</code> then sends the token to that host.

<b>Why it is declined rather than retried.</b> Every excuse needs a list of the things that
would make a "routine" command unsafe. Shell and Markdown each offer an unbounded number of ways
to spell those things, so each round closed one spelling and the next verify found another. The
benefit on real skills was measured at zero.

If false HIGHs from this rule become a real complaint, the safer route is an owner decision
rather than a scanner guess: a policy entry that accepts one named finding on one named skill.
The branch (<code>fix/scan-read-env-precision-narrow</code>, 3b8bc9ca) and every verify's evidence
are kept outside the repo; ask the maintainers.
