# Marketing OS — how to execute and resume every phase

Updated: 25 November 2026 (Asia/Calcutta).
Owner-requested operating procedure and local project memory. **Read before any
phase build, remediation, review or resumption.** This applies to every phase,
including child phases. Use this guide to read the four source documents,
complete each milestone and run its acceptance checks.

This guide is tracked. Keep edits to the project documents in the working tree
until the owner authorizes a commit or publication. See the saved
checkpoint and its linked evidence for the actual application results.

## 1. Mandatory starting sequence

1. Read [the saved checkpoint](#12-saved-checkpoint--resume-here), then inspect the
   current branch, Git status and actual implementation. Verify the named files,
   installed skills/tools and evidence still exist after an environment change.
   Do not infer filesystem state, implementation or approvals from chat memory.
2. Find the current phase in [the blueprint](MARKETING_OS_BLUEPRINT_PLAN.md):
   its scope/completion contract in §6, architecture/correspondence in §10,
   common gates in §5, execution checklist in §11, and decision register in §12.
   Read its current scope and standing decisions. Use the
   [phase reading table](MARKETING_OS_BLUEPRINT_PLAN.md#phase-to-specification-and-verification-table)
   and [milestone sequence](MARKETING_OS_BLUEPRINT_PLAN.md#milestones-for-every-phase).
   Look one phase ahead for interfaces, accepted artifacts and decisions this
   work must hand over.
3. Open the corresponding sections in [Animation](ANIMATION.md) and
   [Design and Layout](DESIGN_AND_LAYOUT.md) and consult the
   [Website Reference Study](WEBSITE_REFERENCE_STUDY.md). Use the blueprint’s
   reading row to start. Record the reference finding that informs the work,
   the accepted project evidence that supersedes it, or why it adds no requirement.
4. Compare those documents with what was actually built. Identify inherited code,
   broken/rejected work, preserved functionality, missing requirements and stale
   documentation. Read the owning code/contracts before changing them.
5. Complete the readiness/placement checks below. Ask about material owner
   decisions; research technical unknowns. Do NOT code an unknown design or
   behaviour just to make progress. Independent understood work may continue.
6. Record the phase's understood scope, decisions, relevant skill/agent assignments,
   implementation milestones and verification evidence needed. Show the proposed
   user flow and explain the decisions that matter before implementing them.
   Start the first milestone whose purpose and acceptance are understood.

Use headings, phase IDs and stable links, not memorized line numbers. A previous
phase PASS applies to its recorded revision/scope. New requirements can reopen
its affected checks; preserve actual historical results.

## 2. How the files work as one specification

| Source | Question it answers | How it is used |
|---|---|---|
| Blueprint | What belongs in this phase; what depends on it; what closes it? | Owns phase scope, acceptance ledger, order, decisions and evidence |
| Design/layout | Where does it go, how is it composed, and why does it belong? | Read the mapped component/page/palette/art/UX requirements and all 39 original checks |
| Animation | What drives it, when does it move/stop, and what if it fails? | Read clocks, state, trigger, interruption, selection, rendering, fallback and budgets |
| Website study | What did the references actually demonstrate? | Learn selective mechanics/asset craft with evidence confidence; do not assume their identity or unverified behaviour is ours |
| Actual code and tests | What is implemented and how do frontend/backend connect? | Trace the real entry/state/data/API path; documents cannot establish runtime truth |
| This guide | How do I turn all that into a completed phase and resume correctly? | Follow the procedure and save the last verified milestone with its evidence |

### Before building each milestone

1. In the **Blueprint**, read the milestone itself and its requirement IDs.
   Record the deliverable, inherited behavior and the next milestone’s dependency.
2. In **Animation**, check the trigger, input, movement, end state, interruption
   and fallbacks for those requirements. Record which ones apply.
3. In **Design and Layout**, check the composition and states, then verify the
   [typography, spacing and geometry scale](DESIGN_AND_LAYOUT.md#5-typography-spacing-and-geometry).
   Record the current tokens or intended measurements for type, padding, gaps,
   gutters and hit targets wherever the milestone touches them. Include the
   relevant widths, wrapping, focus and contrast in the evidence plan.
4. In the **Website Reference Study**, consult the passages relevant to the
   milestone. Record what was observed and which part informs this project.
   If the work has no relevant reference, note the reason in the same row.
5. In **this guide**, use the [required rule sets](#required-rule-sets), choose
   the skills or roles in §5 and decide which visitor action, render or test
   proves the milestone. Implement after reconciling the four readings. Run the
   targeted checks and save results before moving to the next milestone.

Record one row per milestone with the blueprint IDs, links to the relevant
sections in the other three source documents, the scale and rule checks that
apply, the skill or role, the expected user action and the evidence. For
example, Phase 3 M3 links its gallery requirements to the input and fallback
rules in Animation, the gallery layout and target sizes in Design and Layout,
and the Orbit Sphere clip in the study. Its regression moves the cursor with
zero buttons held, then clicks once to open the selected image’s dossier.

A phase ledger is not a rigid feature list. New owner feedback, a new relevant
reference or a discovered integration fact must be reconciled into ALL affected
phases and corresponding sections in BOTH other files. Resolve contradictions,
mark superseded choices and invalidate affected evidence before continuing.
Do not quietly implement against one file while the other two describe another
experience. The owner's latest explicit decision takes precedence; ambiguity is
an owner question, not permission to guess.

<a id="required-rule-sets"></a>
### Required rule sets

Use this list at milestone planning and again at the phase audit. The linked
sections hold the full wording. Put applicable requirements into the milestone
row before coding, then record the evidence and verdict at review.

| Rule set | Where to read it and what to check |
|---|---|
| **10 CSS techniques (C01–C10)** | [CSS technique register](DESIGN_AND_LAYOUT.md#additional-cssdesign-technique-register--17-november). Review nested radii, translucent borders, OKLCH colours, gradient interpolation, icon stroke weight, carousel edge fades, blur during icon swaps, dark-mode elevation, mobile viewport units and multiply blending. Apply each where its underlying pattern exists. |
| **39 design checks** | [20 ways to unslop the design (U01–U20)](DESIGN_AND_LAYOUT.md#a-all-20-ways-to-unslop-the-design) plus [19 AI-design-slop indicators (S01–S19)](DESIGN_AND_LAYOUT.md#b-all-19-supplied-ai-design-slop-indicators). Read the current wording for each applicable ID before building. Check the approved paper/dither, the green-status-dot exclusion, useful icon/label choices and specific hero copy. Give each of the 39 its own evidence and verdict in the phase audit. |
| **Animation rules and acceptance** | [21 motion notes (M01–M21)](ANIMATION.md#7-timing-and-all-21-supplied-motion-notes), [motion acceptance checks (A01–A24)](ANIMATION.md#12-motion-acceptance-checklist) and [physical-scene principles (P01–P13)](ANIMATION.md#motion-and-physical-scene-principles). Check actual timing, interruption, input ownership, useful feedback and fallback. |
| **UX laws (P14–P21 and applied criteria)** | [UX and interface principles](ANIMATION.md#ux-and-interface-principles) and [design criteria](DESIGN_AND_LAYOUT.md#15-ux-principles-added-to-the-research-and-review-criteria). Include visible comparison selections, a first-use task and explicit generation and review actions in the owning milestone. |
| **Sitewide reference-application checks (V01–V12)** | [Reference-application checklist](DESIGN_AND_LAYOUT.md#c-sitewide-reference-application-checks). Verify the milestone fits the connected journey and preserves the applicable reference decisions and usability safeguards. |

For every rule set, record `PASS`, `FAIL`, `BLOCKED` or `N/A` with evidence or
a reason. Use `N/A` for a technique whose underlying pattern is absent, such
as an edge fade when there is no horizontal carousel. A missing required
behavior remains `FAIL` or `BLOCKED`.

## 3. Understand, research or ask — before coding

| Situation | Action before dependent work |
|---|---|
| Already confirmed decision | Read and use it; do not ask the owner to explain it again |
| Library/API/scroll/rendering technique is unclear | Inspect existing code and official source/docs, run a small isolated proof if useful, record what it establishes and its limits |
| Reference behaviour is uncertain | Read supplied study/source or inspect available evidence; mark unknowns honestly and design our explicit contract |
| Product intent, placement, copy, hierarchy or feel is unclear | Name the affected user path. Offer a recommendation and a concrete alternative or still. Ask the owner the question that changes the build. Keep dependent decisions pending. |
| Owner cannot judge a visual choice from words | Produce bounded composition/still comparisons for review, label proposals; do not require the owner to invent the placement or approve unseen final art |
| Existing documents disagree | Reconcile all three with the latest decision; ask if the intended product consequence remains ambiguous |
| Needed tool/skill is missing | Check actual tool inventory and installed manifest; select an appropriate existing alternative or explain the specific capability gap before adding a new dependency/integration |

Ask concise, specific questions with the reason and a recommendation. Do not
substitute repeated general inspiration requests for implementation. Research
must answer a defined uncertainty. Use the existing app, study, upstream docs or
a small proof for mechanics. If the answer depends on what the visitor should
see, ask before implementing that choice. A reference video can clarify timing
or composition when needed. Record its limits if it only shows touch or scroll.
Keep independent work moving while a required answer is pending.

## 4. Placement and behaviour record for every chosen technique

Before implementing a trend/component, record these fields in the active phase:

```text
Technique/component and requirement ID:
Product/visitor purpose:
Exact page/section/object and size/composition relationship:
Trigger and clock: scroll, pointer/focus, explicit click, actual asset/API pending:
When ON / when OFF / what the final readable state is:
Data/source binding and allowed backend effects:
Interaction, cancellation, keyboard and focus behaviour:
Static/reduced-motion/failed-asset equivalent:
Relevant palette/art/spacing/contrast/performance constraints:
Current decision: confirmed / proposed trial / pending visual comparison:
Owner question or technical research still needed:
Owning phase + later phases that inherit/test it:
Implementation and evidence required:
```

“Dithering is liked,” “use a loader,” or “add the component somewhere” is not a
ready placement record. Do not automatically add every technique to every phase;
assign meaningful ownership and preserve/test accepted treatments in later work.
An omitted optional technique gets a reason; an absent REQUIRED feature is not N/A.

### Current placement understanding — 19 November

| Item | Confirmed meaning / current placement | Trigger, limits and next evidence |
|---|---|---|
| Paper/graphite | Existing light page; compare subtle static graphite with plain | Site surface stays quiet/readable; exact grain comparison still reviewed |
| Dithering | WEBSITE-WIDE visual direction, explicitly not limited to agent previews | Exact hero/page treatment still needs visual composition work alongside Wordmark; do not filter all text/UI or assume agent-only scope |
| Pixel loading | INSIDE the loading visual/agent stage; page/navigation remain usable | Actual assets/components loading only; immediate ready/cached path, honest failed/retry state; no full-page arrival cover, fake percentage or artificial delay |
| Vector Wordmark | Current-size first-screen product name, with Marketing Helper as working copy | Nearby letters reveal pointer-local guides, squares and coordinates. Preserve a crisp resting heading and a reduced-motion equivalent. |
| Spider Button | Explore the agents, confirmed earlier | Stable native action/focus/hit area; bounded palette-adapted effect, direct exploration and no inference |
| Agent gallery | Third section. The Anti Gravity candidate has 20 named artifacts and five role controls. Its pixel-art SVGs are scoped to the Orbital Sphere and matching dossier artifacts. | Lenis smooths desktop wheel travel. Review inner hover, edge rotation and drag. Activation opens the non-modal desktop drawer or narrow modal. Wave remains a local trial. |
| Section glide and header | Normal-flow headline and actions, quiet intro then orbit. Trial visible links and a bounded expandable alternative. | A scroll-linked handoff holds on pause and reverses on reverse. Hover and focus give feedback. Explicit activation opens an optional drawer. Phase 9 settles the chosen treatments. |
| Role explanation | Separate How it works action, one shared stage, PR first | Five named 2D motion instruments: Phase 6 **Redline Claim Inspector** (SVG tether + forked governance rails), 7A **Positioning Axis Lock**, 7B **Signal-to-Checklist Storyboard**, 7C **Dual-Path Quote Comparator**, 7D **Format Filter & Stage Run-Sheet**. Shared `Play / Pause / Replay / Close` + clickable `[01]–[03]` beats and static posters. |
| Page choreography & StringTune (Phases 9–10) | Current Hero locked untouched. Scoped `@fiddle-digital/string-tune` (`StringProgress`, `StringSplit`, `StringReveal`, element-level `StringParallax`/`StringGlide`, dark-band `StringSpotlight`; internal smoother OFF so `Lenis` owns scroll) | Phase 9: `#introduction` scroll-scrubbed words + Arrakis stippled ring + `[01]–[03]` step highlight; `#agents` reversible Freeland-style sphere unfold; `#results` calm `StringReveal`; reversible CSS `clip-path: inset(...)` aperture into the **Dark `--ink` Procedural Canvas2D ASCII-over-Wave Footer Wordmark** trial + `54–58px` Peak-End Console CTA (`D07`/`D12`/`P25`). Phase 10: light-paper scrubbed lead-in + reversible `clip-path` aperture into **Dark `--ink` `#how-its-built` 3-column architectural band** with subtle warm `--yellow` `StringSpotlight` (`6–10%` alpha) and scoped **Agentic-Build 1/2/5-agent SVG cursors** inside the interactive architecture diagram (`< 3 kB`, DOM/SVG, static under reduced motion). |
| UI craft & UX principles (`D01–D12`, `P22–P25`) | Sitewide craft guardrails synced 29 November across Showcase (Phases 6–10) and Console/Login (Phase 11) | Enforce `D01–D12` (baseline-aligned mixed text, regular `400` body, sentence-case action buttons, dark-band `--yellow` restraint, right-aligned `tabular-nums`, empty-state CTAs, warm Console neutral unification, persistent top input labels & separated destructive actions) and `P22–P25` (**Origin awareness**, **Interruptible motion**, **Von Restorff effect**, **Peak-End rule**). Eight heavy WebGL/physics concepts (HTML-in-Canvas 3D flythrough, Navier-Stokes fluid, 150k particles, Genie scroll, 3D `.glb` flip, Hyperspace tunnel, Object click physics, Cylinder carousel) are explicitly set aside in `WEBSITE_REFERENCE_STUDY.md §7`. |

The owner corrected an agent-only dithering assumption. The next design task is
not “where do you want me to put dithering?” again. Prepare concrete original
arrival/page compositions showing Wordmark and dithering together, for example
an atmospheric dithered artifact/image field supporting readable foreground
identity versus a larger dithered focal artifact carried toward discovery. These
are candidate compositions, not adopted assets, final layouts or automatic code.
Compare them with plain/graphite so the treatments have distinct jobs. Bring
actual frames for review; maintain the exact palette and the connected story.

These decisions propagate beyond the initial phase: comparison, scene art,
production choreography, engineering/console surfaces where appropriate, device
review and release must preserve the chosen system. Do not force dithering onto
reading surfaces or recreate the effect in every phase simply to tick a box.

## 5. Choose and load skills deliberately

First read the relevant SKILL.md and any referenced material needed for the actual
step. Check the installed [inventory](/workspace/agent-toolkit/README.md),
[manifest](/workspace/agent-toolkit/manifest.json) and
[workspace rules](/workspace/agent-toolkit/WORKSPACE_RULES.md). Installed files are
usable directly here; their presence does not create new tools or web-menu entries.

| Work | Required/default skill or role | Concrete use / limit |
|---|---|---|
| Phase implementation/remediation | [Ponytail](/workspace/agent-toolkit/skills/ponytail/SKILL.md) by default | Apply Occam’s razor here. First try existing project code or a platform feature that fully meets the requirement. Add a dependency or abstraction when there is a concrete benefit. Preserve the complete scope, accessibility, validation and tests. Pair with a focused skill when useful. |
| Design craft and rendered review | [Hallmark](/workspace/agent-toolkit/skills/hallmark/SKILL.md) | Apply our custom identity, quality gates and real rendered evidence; no random theme/palette or rule that ends required fixes early |
| Translate actual design evidence to code | [build-design](/workspace/agent-toolkit/skills/build-design/SKILL.md) | Map supplied/reviewed frames to project tokens/components and compare actual render; inspiration is not a pixel-perfect brief; estimates are labelled |
| Authored product stills and walkthroughs | [Stageshow](/workspace/Marketing-OS/.agents/skills/stageshow/SKILL.md) | Phase 5 M2 for PR & Policy stills and the result poster. Phase 6 M2/M4 for playback and desktop/narrow rehearsal. Reuse where another role needs an authored illustration. Use project tokens and components. Keep the cursor and scene clock local. |
| React state/components/motion integration | [React specialist](/workspace/agent-toolkit/agents/react-specialist.toml) | Delegate a specific implementation or review boundary, permitted files and acceptance; no vague “improve UI” assignment |
| Phase completeness audit | [Ponytail audit](/workspace/agent-toolkit/skills/ponytail-audit/SKILL.md) | Explicitly extend report scope to every phase item + both counterpart specs + actual design evidence; skill alone is not a magic checklist verifier |
| Phase/connected-code review | [Ponytail review](/workspace/agent-toolkit/skills/ponytail-review/SKILL.md) | Read all implemented phase code and connected frontend/backend callers/tests, including relevant unchanged paths |
| Broader interface gap | better-interface, better-layout, better-ui, typography/colour/accessibility skills | Load the specific skill matching the observed gap; do not stack every skill by default |
| Backend/API/data/security/evaluation gap | Installed backend/API/Python/database/security/test/LLM/eval roles | Select by actual boundary; provide exact task/context/output and preserve session/model scope |
| Browser reproduction/capture | Existing project Playwright harness; webapp-testing helpers where useful | Keep real test configuration and dev/built paths; helper success does not prove app success |
| Missing capability | Inspect available tools/skills, then identify the smallest sufficient addition | Do not pretend a skill supplies unavailable Figma/browser access; preserve user-invoked-only restrictions and real permissions |

Hallmark/build-design help with the phase's design work; they do not define a new
product. For a backend-only change, verify its effect on existing UI/data contracts
instead of inventing a new visual. Phase 0 uses source/document/decision review,
not fictitious app renders/tests. Pair skills by purpose. Use Hallmark with build-design for visual work, and use
the existing Playwright harness with webapp-testing or better-accessibility for
a concrete browser or keyboard question. At the last milestone run the
required audit and review plus the selected checks from the owning skills.
Consider an addition only for a specific known capability gap.

Stageshow’s [framing](/workspace/Marketing-OS/.agents/skills/stageshow/references/framing.md)
and [rehearsal](/workspace/Marketing-OS/.agents/skills/stageshow/references/rehearse.md)
complement Hallmark and build-design. Use original product content and the
project’s Playwright harness. Verify the result poster, both shipping widths,
focus and interruption, and that playback has no generation, review or memory
side effects. The skill is installed in the local toolkit. See the
[library study](WEBSITE_REFERENCE_STUDY.md#illustration-and-rendering-tools) for
Phase 11’s Pretext trial and the Spark and Canvas UI dispositions.

### Subagent handoff and return contract

Give each delegated agent: current phase/revision, source/decision links, exact
scope/files, parent-known issues, owner choices, acceptance items, allowed writes,
required tests/evidence and what it must not change. Ask for questions before it
implements an unknown design. Require the return to identify changed files,
findings, actual commands/results, unverified items and remaining decisions.
The parent reads and integrates the result, then checks combined behaviour. An
agent saying “done” does not close the phase or establish a test/visual PASS.

## 6. Build, completeness audit and remediation

<a id="milestone-checkpoints"></a>
### Milestone checkpoints

Follow the blueprint's [five milestones per phase](MARKETING_OS_BLUEPRINT_PLAN.md#milestones-for-every-phase).
M1 captures inherited behavior, the milestone deliverables, owner choices and
the evidence expected at each stop. M2–M4 produce bounded, inspectable
artifacts with targeted tests. Save the completed milestone's exact code
revision or worktree state, reviewed artifact, observed evidence and next action.
Keep at least two meaningful atomic commits per authorized implementation
phase. A milestone may refer to several commits or a working checkpoint.

If an artifact is rejected or a later check fails, locate the owning milestone,
preserve the accepted evidence elsewhere and repair the affected work. Keep
the repository history intact and rerun the dependent checks. M5 reviews the
whole phase on the final candidate.

1. Build the understood milestone with the selected implementation and focused design/React support.
   Make coherent bounded changes and targeted checks, preserving existing code,
   data, backend contracts and the original capture/Claude snapshots.
2. Run Ponytail audit as a READ-ONLY report of the implemented phase against the
   current phase contract, design/layout, animation and relevant reference/owner
   decisions. Use the [required rule sets](#required-rule-sets) for the phase
   checklist. Include every assigned component, background and motion treatment.
3. For each requirement report `ID | exact requirement | implementation/file |
   observed evidence/test/revision | PASS/FAIL/BLOCKED/N/A + reason`.
   Check that an effect is in the right place and behaves correctly, not merely
   that an import/file/keyword exists. Runtime/design evidence cannot be replaced
   by source-only assertions or an unchecked copied checklist.
4. Audit/review do not silently edit. Use a separate Ponytail implementation pass
   to fix missing/wrong work; repeat the relevant audit until the required result
   is supported or a precise real blocker needs the owner. Do not discard a row,
   change requirements to match the code or misuse N/A to hide incomplete work.
5. When feedback changes the intended design, update all affected specs/phases
   BEFORE rebuilding. Record what was rejected and why. A new composition still
   needs actual review; a trial approval is not approval of an unseen final design.

## 7. Code review and complete verification loop

After completeness remediation, run Ponytail review on the whole implemented
phase and connected code. Read callers, dependencies, tests and frontend/backend
boundaries; do not limit it to the diff. Fix concrete findings in a build pass
and re-review. At M5 run the complete gate **from Phase 1 through the current
phase or child** on the final revision. Map shared suites to all applicable
phases and record each phase's distinct acceptance checks in order. For
example, Phase 5 includes all Phase 1–5 checks on the same candidate:

- Backend and frontend unit tests; backend integration tests.
- Browser end-to-end integration in development AND compiled-app mode, through
  actual frontend→Flask authentication/session/response contracts.
- Frontend build/lint, meaningful console/page-error and state regressions.
- Registered API healthy/auth/cache/origin contracts and the existing backend
  phase security checklist with stack applicability and real unresolved limits.
- All five specialist runs, chat continuation/scoped memory, triage, digest,
  history/detail, decision-specific human review/reload/new decision, export/logout.
- Normal-motion visual/interaction inspection, static/reduced-motion/failure
  equivalents, relevant performance/resource and existing device safeguards.

### Test commands and evidence

Run the milestone-specific tests as each milestone finishes. At phase close,
run the [shared verification runner](../tools/verify_phase.py) from the repo
root. For example, use the following for Phase 4 and substitute the current
phase ID for other phases.

```bash
.venv/bin/python tools/verify_phase.py F04 --output /tmp/marketing-phase-4-verification
```

The runner executes backend unit and integration tests, frontend unit tests,
lint, build, Vite browser tests and compiled-app browser tests. Attach its
`report.json` and logs to the checkpoint. On the same candidate, record the
phase-specific acceptance checks, API/security scope and manual visual and
interaction evidence described in the [Blueprint gate](MARKETING_OS_BLUEPRINT_PLAN.md#5-mandatory-gate-for-every-implementation-phase).
Keep executable tests in the existing test suites. Use controlled inference,
test identities and temporary databases. For a guide-only edit, verify the
document links and procedure against the runner and record that scope.

### Simulate how a visitor actually uses this phase

Traverse its full journey, not isolated components: enter normally and directly,
scroll forward/back/stop, select all reachable roles, click/keyboard/focus, change
selection mid-transition, leave/return/deep-link/back, resize/zoom, slow/fail
assets/API, toggle reduced motion, and inspect useful loading/empty/error/results.
Verify consistent padding/type/colour/icons/art and actual focus/hit targets.
Showcase actions remain read-only; explicit console actions reach the correct
backend and retain real review/session state. Carry prior accepted treatments
through these paths. Test only actually owned/available systems; recorded
infrastructure-layer limits are not invented passes.

Return a failure to the owning milestone, fix it, repeat the affected audit
and code review, then rerun cumulative verification on the new revision.
Record owner visual acceptance and technical evidence separately before
opening the next phase.

<a id="browser-and-server-security-checks"></a>
### Browser and server security checks

Use the existing application and browser suites with local fixtures and
controlled inference. Add the following coverage at the next implementation
verification and carry it through the common gate. Record each test’s scope
and evidence alongside the [Blueprint gate](MARKETING_OS_BLUEPRINT_PLAN.md#5-mandatory-gate-for-every-implementation-phase).

| Check | Evidence to record |
|---|---|
| Provider secret stays server-side | Scan tracked files and history with redacted results. Build with a dummy provider key and verify it is absent from served files, browser responses and client logs. |
| Record access follows server authorization | Verify decision, thread and review routes with changed or missing IDs, anonymous access and the actual operator and agent scopes. Check authenticated negative cases where a scope boundary exists. Confirm failures leave saved state alone. Direct `/console` entry exposes only the login interface to visitors. |
| Retrieved text stays untrusted | Use a controlled source fixture with instruction-like text. Verify the result remains evidence, with no unauthorized access, review decision or memory write. Keep the existing checks for direct user prompts, quotas and invalid request shapes. |

For surfaced text, verify React renders untrusted saved labels and content as
text in the actual browser where applicable. Check real numeric bounds and bound
query parameters on server input. Checkout, payments, redemption, public signup,
code login and uploads receive specific tests if those features enter scope.

### Backend gap discovered during any phase

1. **Log it in the discovery phase immediately.** Add a named extra repair step
   to that phase's blueprint contract and assign a stable ID in the
   backend checklist.
   Record the phase and date found, affected contracts and earlier phases, and
   the observed failure. Keep the discovery phase even if the defect is older.
2. **Audit and review the cause.** Use read-only Ponytail Audit to trace the
   connected paths and Ponytail Review to check the failure mechanism and fix
   boundary. Record failure-before evidence and the exact expected behavior.
3. **Fix it in the active phase with Ponytail.** Make the smallest complete
   repair. Run the targeted regression, re-audit, then run Ponytail Review on
   the repaired code and connected callers. Repeat if either finds a problem.
4. **Restart verification at Phase 1 and work through the discovery phase.**
   Review each phase's full contract with both counterpart specs on the current
   cumulative code. Run its distinct acceptance and workflow checks, including
   affected failure states and the recorded gap regression. Run all six shared
   test lanes and the complete applicable backend/security checklist on that
   same revision. Link one shared run to each phase that uses identical suites
   and record the distinct acceptance evidence and verdict for every phase in
   order. Example: a Phase 4 discovery requires the Phase 1, 2, 3 and 4 checks.
5. **Close with evidence.** Keep the gap open until the targeted repair and the
   full cumulative cycle pass. A failure or a new gap returns to the relevant
   audit/repair step and restarts verification on the repaired revision. Mark
   the gap verified and retain the historical failure and fix record. Track
   unavailable required checks as blocked and keep the existing owner visual
   review in force for the phase. Resume remaining work in the discovery phase
   from its updated contract.
6. **Publish the verified backend fix on `main`.** Use the owner's standing
   instruction and verify the actual GitHub revision. If the repair was made
   while on `feat/frontend-overhaul`, split out the backend code and its tests
   for `main`, preserving the API-only entry point. Keep the fix available to
   the overhaul and cover any affected browser flows there. Record the `main`
   commit and backend test evidence in the gap register.

## 8. Operating diagram — follow it, do not just store it

```mermaid
flowchart TB
    Resume["Read AGENTS and this guide; verify checkpoint/files/code"] --> Read["Read milestone in Blueprint, then Animation, Design and Layout, and Website Reference Study"]
    Read --> Understand{"Do purpose, placement, behaviour, data and tests make sense?"}
    Understand -->|"Technical gap"| Research["Inspect code/docs/source; bounded proof; record limits"]
    Research --> Read
    Understand -->|"Owner/art choice"| Ask["Concrete question or visual alternatives; await required answer"]
    Ask --> Update["Record decision; update all affected specs/phases; invalidate affected evidence"]
    Update --> Read
    Understand -->|"Yes"| Build["M1–M4: understood scope, selected implementation and design skills, targeted checks"]
    Build --> Progress["Save milestone evidence and next checkpoint"]
    Progress -->|"Next build milestone"| Read
    Progress -->|"M5"| Audit["Ponytail completeness audit: reconcile all four source documents and apply the required rule sets"]
    Audit --> Complete{"Every required item implemented correctly?"}
    Complete -->|"No"| Fix["Ponytail remediation; update specs first if intention changed"]
    Fix -->|"Owning milestone"| Build
    Complete -->|"Yes"| Review["Ponytail review: whole phase and connected code; repair/re-review"]
    Review --> Clean{"Code-review findings resolved?"}
    Clean -->|"No"| Fix
    Clean -->|"Yes"| Tests["Cumulative Phase 1 through current: unit/integration/E2E/build/lint/API/security/user simulation"]
    Tests --> Pass{"Current final revision passes all required checks?"}
    Pass -->|"No"| Fix
    Pass -->|"Yes"| Owner{"Owner accepts actual design/motion?"}
    Build -.-> Gap
    Audit -.-> Gap
    Review -.-> Gap
    Tests -.-> Gap
    Gap["Backend gap found during any step"] --> Log["Add repair step to discovery phase and record gap in backend checklist"]
    Log --> Trace["Ponytail Audit and Review trace the failure and fix boundary"]
    Trace --> Repair["Ponytail repair and targeted regression; re-audit and review"]
    Repair --> Cumulative["Review and retest Phase 1 through discovery phase on repaired code"]
    Cumulative --> Result{"Gap and all required checks pass?"}
    Result -->|"No"| Trace
    Result -->|"Yes"| Owner
    Owner -->|"Reject/change"| Update
    Owner -->|"Pending"| Hold["Keep OPEN; save exact pending review"]
    Owner -->|"Accept"| Save["Save exact completion evidence and checkpoint"]
    Save --> Next["Read next phase afresh; reconcile all four source documents and open questions"]
    Next --> Resume
    Interrupt["Interruption/context change at any point"] --> Checkpoint["Save current phase/decision/evidence/next action"]
    Checkpoint --> Resume
```

## 9. Finish one phase, then understand the next

After a real phase exit, open the next phase's contract, design/layout and
animation sections and the reference cue in the blueprint's phase reading
table. Compare them with the accepted implementation. Record what carries
over, what changes and which checks still apply. Save the dependencies, open
owner choices and first milestone of that next phase.
Ask new dependent questions; research unfamiliar mechanics before coding. Update
that phase contract and both counterparts. Do not implement the next phase by
remembering an old fixed plan or blindly cloning the previous phase's effects.
For example, after Phase 3 passes, read Phase 4 comparison requirements; do not
assume its selection, pair layout and stage handoff are already solved by gallery
rotation. The same procedure repeats through every phase and child phase.

## 10. Living record, not perfect chat memory

This file and local AGENTS.md are the durable lookup mechanism in this workspace.
They do not guarantee perfect model memory or survive a workspace recreation by
themselves. At resumption verify presence; if missing, report it and recover from
available evidence rather than claim to have read them. Do not reinstall or
reapply changes merely because the environment was published.

Update the checkpoint before yielding/after meaningful decisions, changes,
reviews, failures or tests. Keep references in the three authoritative specs and
phase evidence records; this guide points to them rather than duplicating entire
reports. Do not store keys or private runtime values. No unsupported PASS or
silent transformation of a pending proposal into a confirmed requirement.

## 11. Checkpoint fields to maintain

```text
Current phase + contract revision + actual status:
Active milestone and last verified milestone:
Branch/HEAD + relevant uncommitted changes:
Inherited behavior, planned deliverables and next-phase dependencies:
Last owner decisions and superseded assumptions:
Requirement IDs and linked design/layout, animation and relevant study evidence:
Feature placement/trigger decisions and pending visual questions:
Technical unknowns + research/proof outcomes:
Skills read/used and scoped agent assignments:
Actual code/assets changed, preserved data and important boundaries:
Completeness audit, remediation and code-review results:
Tests run against which revision + evidence paths + untested items:
Backend gap IDs, discovery phase and cumulative verification status:
Owner visual review: accepted/rejected/pending, exact artifact:
What remains, the single next action and the milestone to reopen on failure:
Next-phase eligibility and why:
```

## 12. Saved checkpoint — resume here

**Motion direction & ascending roadmap sync, 29 November (HEAD `049b74d` on `feat/frontend-overhaul`).**
After reviewing three owner-supplied recordings (**Antimatter**, **Jasper Freeland**, **Arrakis**), four hero archetypes, and the **StringTune** module catalog (<https://tune.fiddle.digital/docs/modules/>), the owner locked the following direction across all five planning docs (kept in local working tree; no application code modified in this doc-sync pass, and the earlier temporary `PixelBackdrop` experiment was cleanly rolled back):

- **Order:** Preserve strict ascending numerical execution — **Phase 6 → 7A → 7B → 7C → 7D → 8 → 9 → 10 → 11–14**.
- **Hero:** Locked as-is (`Marketing Helper` + `VectorWordmark` + `TopDock` + `InteractiveButton` + `SpiderWrap` + `Example brief`).
- **Pre-Phase-6 M1 start:** Clear the two open `0c12db8` verification items (`TopDock.jsx` ESLint missing `startLoop` dependency; `SpecialistDropdown.jsx` Axe `role="separator"` inside `listbox`).
- **Phases 6 & 7A–7D (5 bespoke 2D motion instruments):** Replace flat generic stage notes with five domain-authentic interactive 2D instruments (`Play / Pause / Replay / Close` + clickable `[01]–[03]` beats + static reduced-motion posters): **Phase 6 PR & Policy** (*Redline Claim Inspector*), **7A Branding** (*Positioning Axis Lock*), **7B Social Community** (*Signal-to-Checklist Storyboard*), **7C Product Marketing** (*Dual-Path Quote Comparator*), **7D Field Events** (*Format Filter & Stage Run-Sheet*).
- **Phase 9 (Scroll Choreography + Dark ASCII Footer Trial):** Install `@fiddle-digital/string-tune` using ONLY scoped `StringProgress`, `StringSplit`, `StringReveal`, and element-level `StringParallax`/`StringGlide` (with StringTune's own scroll-smoother OFF so `Lenis` remains sole scroll transport owner) to build `#introduction` scroll-scrubbed words + Arrakis stippled ring + `[01]–[03]` step highlight, `#agents` reversible Freeland-style sphere unfold, calm `#results` reveal, and a reversible CSS `clip-path: inset(...)` entry into the **Dark `--ink` (`#050d09`) Procedural Canvas2D ASCII-over-Wave Footer Wordmark** visual trial paired with a prominent `54–58px` Peak-End Console CTA (`D07`/`D12`/`P25`; 0 MB raw video; `T02`/`S14` revised cleanly).
- **Phase 10 (Dark `#how-its-built` Engineering Band + Agentic-Build SVG Cursors + Real-Company Cases):** Light-paper scrubbed lead-in entering via reversible `clip-path` aperture into a crisp dark `--ink` (`#050d09`) 3-column architectural band (baseline-aligned `[01]–[03]` `D04`, warm `--yellow` `6–10%` `StringSpotlight`, staggered `Glide`), interactive 1/2/5-agent workflow diagram with scoped **Agentic-Build SVG cursors** (1, 2, or 5 labelled cursors tracing only mode-touched stages; `< 3 kB`, static under reduced motion), right-aligned tabular numbers (`D10`), and concise 20–35 word case previews.
- **Kinetic concept audit, UI craft `D01–D12`, & UX/motion principles `P22–P25` (29 Nov):** Recorded the 10-concept kinetic/WebGL research disposition in `WEBSITE_REFERENCE_STUDY.md §7` (2 scoped adaptations above; 8 heavy WebGL/physics concepts explicitly set aside), locked `D01–D12` in `DESIGN_AND_LAYOUT.md §5` (including Phase 11 Console warm-neutral unification, persistent top input labels, separated destructive actions, action-specific buttons, and empty-state CTAs), and added/promoted `P22–P25` (**Origin awareness**, **Interruptible motion**, **Von Restorff effect**, **Peak-End rule**) across `ANIMATION.md §14` and `DESIGN_AND_LAYOUT.md §15`.
- **Single next action:** Begin **Phase 6 M1** (clear the 2 open `TopDock`/`SpecialistDropdown` lint & Axe fixes, then build and rehearse the **PR & Policy Redline Claim Inspector** timed playback).

**Test-only update on `0c12db8`, 29 November.** The three browser specs now
exercise the combobox with mouse and keyboard, use accessible button names,
and verify the loaded dossier responds to a wheel gesture while keeping the
toolbar pinned and the page stationary. All 44 tests passed in
[development](/workspace/reviews/0c12db8/test-updates/final-vite/results.log)
and [compiled mode](/workspace/reviews/0c12db8/test-updates/browser-compiled.log).
The 426 backend tests, 91 frontend unit tests and build also passed. The
test updates were pushed in `4658d04` on `feat/frontend-overhaul`. The owner
asked for a second opinion before changing
the production UI. The `TopDock` lint finding and expanded listbox
accessibility finding remain open.

**Overhaul verification at `0c12db8`, 28 November.** The pulled revision's
[full suite](/workspace/reviews/0c12db8/full-suite/report.json) ran all six
lanes. The 426 backend and 91 frontend unit tests passed, as did the build.
The same eight cases failed in both 44-test browser suites. Six still
expected native select controls. The other two assumed one DOM text copy
per button and checked dossier scroll before its content was ready.
Diagnostic copies using the current controls, accessible names and settled
content passed. The checked-in suite remains red. Lint flagged a missing
`startLoop` effect dependency in `TopDock`. The expanded selector also
failed [Axe](/workspace/reviews/0c12db8/dropdown-accessibility.json) because
the listbox contains children with `role="separator"`. Resume from this
revision's evidence for Phase 6 readiness.

**Frontend publication.** The owner authorized two commits on
`feat/frontend-overhaul`. GitHub now points to `ddb7ca0` (PR claim
explanation), after `1bda456` (specialist comparison). Each commit's
frontend code and tests match the hashes in its phase verification report.
The planning docs and review evidence are local. See the Phase 5 checkpoint
below for the remaining visual review.

**Phase 6 handoff preparation.** Start from the [Phase 6 contract](MARKETING_OS_BLUEPRINT_PLAN.md#phase-6-completion-contract),
the [scene controls](ANIMATION.md#5-scene-controls-and-comparison-behaviour)
and the owner-selected Claim markup [opening](/workspace/reviews/phase-5/markup-claim-1440.png),
[checkpoint](/workspace/reviews/phase-5/markup-checkpoint-1440.png) and
[result](/workspace/reviews/phase-5/markup-result-1440.png) frames. The visitor
should see the original wording, the connection between the flagged phrase
and FTC guidance, then the revised wording and distinctly labelled human-review
requirement. Use Stageshow rehearsal to test pace on desktop and in the narrow
dossier. Time-based playback starts from explicit **How it works** when data is
ready. Preserve reading access, freeze the beat on pause, and hold the result
when the sequence finishes. Close, role switch, Back, and reduced-motion
changes must cancel the active timeline. Use the Phase 5 static poster and
[measured cost](/workspace/reviews/phase-5/lifecycle.json) as the fallback and
baseline. Integrated visual review remains open. This checkpoint introduces
no playback code.

**Phase 5 starting checkpoint, 28 November.** The owner authorized starting
Phase 5. The Phase 4 technical report still applies to its working-tree
candidate. Its visual sign-off has not been separately recorded.

| Milestone | Requirement and evidence |
|---|---|
| M1 · Scope and bindings | [Phase 5 contract](MARKETING_OS_BLUEPRINT_PLAN.md#phase-5-completion-contract), [design](DESIGN_AND_LAYOUT.md#8-role-specific-2d-explanations), [motion](ANIMATION.md#4-role-specific-2d-explanation-family) and [study](WEBSITE_REFERENCE_STUDY.md#illustration-and-rendering-tools). The [PR record](../frontend/public/examples/pr.json) supplies brief, result, rationale, considerations, cited guidance and the review-required flag via the existing catalog. The source guides wording. The example describes a proposed communication and separately requests human review. |
| M2 · Visual review | Owner selected **A · Claim markup** after reviewing [two layouts](/workspace/reviews/phase-5/phase-5-layouts.html). Stageshow framing uses the existing dither and paper, 16 px body type and 44 px controls. [Prototype checks](/workspace/reviews/phase-5/preview-checks.json). |
| M3 · Implementation | Claim markup opens from either surface in the existing shared stage. It reads through the existing catalog and shares its loader with the comparison and dossier. The PR outline stays available while loading and on failure. Retry moves focus back to the stage heading and rechecks a previously unavailable manifest. [Targeted browser evidence](/workspace/reviews/phase-5/targeted-browser.log). |
| M4 · Render and lifecycle | [Integrated checks](/workspace/reviews/phase-5/integrated-checks.json) cover 360–1440 px, both entry points, source attribution, failure and retry. The [targeted run](/workspace/reviews/phase-5/targeted-confirmed.log) verifies the return button is visible after a runtime reduced-motion change. [Lifecycle evidence](/workspace/reviews/phase-5/lifecycle.json) records a 124 ms first opening after catalog load, zero bytes on open, and node/listener counts stable across 12 cycles. The showcase build adds 1.12 kB gzip across JS and CSS relative to Phase 4. |
| M5 · Review and close | [Design audit](/workspace/reviews/phase-5/design-and-motion-audit.md), [connected code review](/workspace/reviews/phase-5/code-review.md) and [cumulative run](/workspace/reviews/phase-5/final-verification/report.json). Capture owner review of the implemented poster and carry the accepted frames into Phase 6. |

The working tree contains the implementation and tests. The standalone
review artifact stays in the local evidence directory. Use the implemented
poster for visual approval and retain its reviewed frames for Phase 6.

**Technical gate passed.** All 426 backend, 91 frontend unit, and 44 browser
tests in each mode passed. Build and lint passed. The backend count includes
16 API contract and 62 security cases. The report hashes match the current
frontend and tests. The dummy-provider build matched the ordinary build
byte for byte, with zero canary hits. Dependency scans reproduced Phase 4
counts. Captures use fallback fonts after the two remote font stylesheets
failed in Chromium. Phase 5 is at M5 for owner review of the integrated
[desktop poster](/workspace/reviews/phase-5/integrated-results-1440.png) and
[narrow dossier](/workspace/reviews/phase-5/integrated-dossier-390.png).

**Phase 4 implementation candidate, 27 November.** Base `a59810a` on
`feat/frontend-overhaul`, with comparison and browser tests in the working tree.
Results starts with Branding and PR & Policy. Each uses its own brief and
recommendation from the existing labelled illustrative catalog. The comparison
persists during an in-page visit and can open one static explanation at a time.
Phase 5 can use this shared stage for the PR stills after Phase 4 owner review.
The current PR record requests human review and contains no decision.

**Technical gate passed.** All 426 backend tests, 91 frontend unit tests and
40 browser tests in each mode passed. The backend count includes 16 API
contract cases and 62 security cases. Build and lint passed with the existing
lint and chunk-size warnings. The final app and test file hashes match the
verification report. Production npm reported zero advisories. The existing
dev npm and installed Python advisory counts remain 15 and 14. See the
[review and security scope](/workspace/reviews/phase-4/code-review.md).
Phase 4 stays at M5 for owner review of Results and the shared explanation.

| Milestone | Evidence |
|---|---|
| M1 · Scope | [Blueprint](MARKETING_OS_BLUEPRINT_PLAN.md#phase-4-completion-contract), [Results composition](DESIGN_AND_LAYOUT.md#7-visitor-facing-agent-comparison), [controls and timing](ANIMATION.md#5-scene-controls-and-comparison-behaviour). Strata demonstrated visual focus. This site applies explicit selection and adds a read-only comparison. |
| M2 · Layout | [Desktop](/workspace/reviews/phase-4/results-1440.png) and [narrow](/workspace/reviews/phase-4/results-390.png) evidence. Reuses paper, ink, dither and typography. The 48 px selects, 44 px actions and aligned desktop fields keep focus on the recommendations. Narrow Results stacks in reading order. |
| M3 · Behavior | [Walkthrough](/workspace/reviews/phase-4/results-walkthrough.mp4) shows the shared explanation and independent replacement. A single browser history entry follows the latest explanation. Return restores its control and scroll. |
| M4 · Checks | [Browser results](/workspace/reviews/phase-4/targeted-final.log) cover ten pairs, empty and single states, invalid and late data, evidence, keyboard, narrow width and Forward after replacement. The connected dossier suite checks all five role outlines and two-level Escape. |
| M5 · Acceptance | [Design and motion audit](/workspace/reviews/phase-4/design-and-motion-audit.md) includes all 39 design checks and the other required rules. Code review repaired stale Forward activation, role reconciliation, missing list markers and source-link wrapping. [Cumulative verification](/workspace/reviews/phase-4/verified/report.json) records the technical gate. Owner review remains pending. |

**27 November, Phase 4 and 5 readiness review at `a59810a`.** Phase 3 is accepted. This is a planning review. The following milestone details are recommendations pending the owner's review. Start from the [blueprint milestones](MARKETING_OS_BLUEPRINT_PLAN.md#milestones-for-every-phase), [comparison layout and PR story](DESIGN_AND_LAYOUT.md#7-visitor-facing-agent-comparison) and [scene controls](ANIMATION.md#5-scene-controls-and-comparison-behaviour).

| Milestone | Phase 4 · Results | Phase 5 · PR & Policy |
|---|---|---|
| M1 | Decide whether the visitor compares different specialist tasks for one company or responses to an identical brief. The five shipped illustrative records support the first. Show one type-led frame using Branding and PR, with each actual brief and result. Proposed initial view is that visible example pair, independently replaceable in Results. | Map the approved example to the claim, source, reason for flagging, proposed wording and review requirement. The current PR example cites FTC guidance and requests human review. It contains no reviewer or decision. If a genuine case is required for the pilot, settle its evidence and permissions before art production. |
| M2 | Build two labelled comparison positions, empty, single and paired states, and explicit remove/replace actions. A third choice replaces only the position the visitor selects. Use the established type, spacing and optional source disclosure. | Use Stageshow for two arrangements of the same three stills, for example an annotated claim with a margin note and a vertically ordered claim, evidence and result. Show both at desktop and narrow widths. The owner chooses on the stills before we build one. The sphere's pixel art is scoped to its artifacts. |
| M3 | Bind each position to its saved example. Either opens the one shared static explanation. Keep the other selection visible or recoverable. A dossier opener returns to its exact artifact, a Results opener to its comparison control and pair, including on browser Back. | Put the chosen PR stills in that stage with readable text and a result poster. The other four roles keep their text explanation. Timed PR playback belongs to Phase 6. |
| M4 | Verify all ten distinct pairs, rapid replacement during a pending load, missing and long data, narrow layout, keyboard, focus/scroll return and zero API writes or inference. A failed slot can retry independently. | Check source attribution and missing review data, asset failure, reduced motion, repeated open/close and cleanup. Measure cold first-open bytes and time against the same build with the stage closed. Record a budget from that evidence for Phase 6. |
| M5 | Owner reviews the working comparison. Complete the design, motion, API and security checks and cumulative Phase 1–4 verification. | Owner reviews the implemented stills and fallback. Repeat the same gates through Phase 5 and hand the chosen frames and measurements to Phase 6. |

The public [catalog](../frontend/src/lib/exampleCatalog.js) currently accepts illustrative examples and rejects incomplete source records. Handle an invalid public record as unavailable with retry. The [PR example](../frontend/public/examples/pr.json) supports a proposed wording change and a review flag. Showing who signed off requires a different record. Phase 10 owns the broader genuine-case and corpus work. The open owner choice is whether the illustrative mode serves these two phases or genuine comparable records need to come forward. The visual approvals above can use the existing references.

**27 November owner decision.** Phase 3 is accepted at `a59810a`. Keep the
current Orbital Sphere Wave. The pause-control observation remains recorded for
later accessibility review. Phase 4 is at milestone 1 scope review. Read the
[Phase 4 contract](MARKETING_OS_BLUEPRINT_PLAN.md#phase-4-completion-contract)
and the [milestone table](MARKETING_OS_BLUEPRINT_PLAN.md#milestones-for-every-phase)
before implementation. Review the layout and availability of comparable saved
examples with the owner.

**27 November verification.** Pulled `feat/frontend-overhaul` at `a59810a`,
which contains `42fd4d4`. The complete automated gate passed with 426 backend
tests, 91 frontend unit tests and 34 browser tests in each of Vite and compiled
Flask. Lint and build passed. The extra browser check covered all 20 named
artifacts, drawer resizing and read-only browsing. The Wave continued beyond
five seconds without an accessible pause control. Phase 3 remains open for that
finding and owner visual review. Dependency and security evidence is in the
[verification report](/workspace/reviews/phase-3-antigravity/verification-a59810a/report.json).

**26 November Anti Gravity handoff.** The owner is publishing the Phase 3
candidate to `feat/frontend-overhaul`. The three main docs record the 20-item
sphere and its dossier behavior. Pixel-art SVGs cover these artifacts only.
The candidate’s technical gate and owner sign-off are open. The earlier
verification applies to the previous revision. The owner will initiate the
Phase 4 milestone discussion. Bring the open items in the
[annotated critique](/workspace/reviews/phase-3-antigravity/critique.md#5-owner-clarification-and-later-phase-review-notes--26-november-2026)
to that discussion and the matching later phases as review inputs.

**25 November planning update.** Use the revised [design and UX checks](#required-rule-sets)
and [security coverage](#browser-and-server-security-checks) at the next phase
gate. Stageshow is available locally for Phase 5 M2 and Phase 6 M2/M4. Pretext’s
trial is scoped to Phase 11 long chat threads. These are planning changes.
The prior technical report and open owner motion review keep their recorded scope.

**25 November branch checkpoint.** The owner requested one frontend commit. GitHub’s
`feat/frontend-overhaul` now points to `bfe4e32` with the tested Lenis, gallery,
dossier return and Vector Wordmark changes. Planning edits and Stageshow remain
local. Resume with owner visual review of the homepage at this branch revision.

**22 November interaction correction.** Baseline `5b6e304`. Reopen M2 for the supplied pointer-only hero shader, M3 for Lenis and free mouse rotation, and M4 for single activation and focus return. Use the [phase milestone contract](MARKETING_OS_BLUEPRINT_PLAN.md#phase-3-milestones), [design counterpart](DESIGN_AND_LAYOUT.md#phase-3-design-counterpart--revision-7-18-november), [motion counterpart](ANIMATION.md#phase-3-animation-counterpart--revision-7-18-november) and [clip study](WEBSITE_REFERENCE_STUDY.md#orbit-sphere-and-moss-island). Earlier results below are dated evidence.

**24 November working-tree review.** M2 now uses the supplied shader on the product name. M3 has desktop Lenis, free mouse rotation and keyboard access to all 25 tiles. M4 restores both focus and document position on return to the initiating location. All five dossiers and the eight-width layout check are in the [interaction audit](/workspace/reviews/interaction-remediation/ui-audit.md). M5 uses the [Phase 1–3 regression report](/workspace/reviews/interaction-remediation/final-verification/report.json) and [desktop walkthrough](/workspace/reviews/interaction-remediation/walkthrough.mp4). Check the report’s technical status on resume. Owner motion review remains open.

- **Phase and milestone:** Phase 3 implementation M1–M4 is complete at
  `cfb4db1` on `feat/frontend-overhaul`. The exact cumulative gate passed
  with 423 backend tests, 64 frontend units and 27 browser tests per mode.
  M5 stays OPEN for the owner's integrated motion review.
  [Phase 3 audit](/workspace/reviews/phase-3-final/completion-audit.md)
  · [Walkthrough](/workspace/reviews/phase-3-final/walkthrough.mp4)
  · [Exact revision gate](/workspace/reviews/phase-3-final/final-verification/report.json)
- **Branches:** GitHub's backend-only `main` was last recorded at `26e809a`.
  On 20 November the owner requested a GitHub review branch for Anti Gravity.
  GitHub's `feat/frontend-overhaul` was verified at `cfb4db1` after publishing
  the two Phase 3 code commits, `d86a0d5` and `cfb4db1`. The earlier Phase 3 grounding,
  recording, API security and SQLite startup fixes were applied to `main` in
  `e784184`, `37a26ca` and `26e809a`. Main passed 409 backend tests and three
  fresh two-worker container smoke checks. Further verified backend repairs
  ship to `main` as they are found and fixed. Use `feat/frontend-overhaul`
  for redesign work. A merge preview confirmed that the eventual merge retains
  the full frontend. [Branch verification](/workspace/reviews/phase-3-backend-main/branches-after.txt)
- **Prior evidence:** The earlier passing report tested the preview's application,
  asset and test files as working changes on base `91d3a01`. Repair commit
  `ae0f902` and preview commit `de85bb2` record the two changes separately.
- **Pushed cleanup:** The connected draft is the sole homepage. The
  former showcase, static foundation and paper study have been removed from
  the source. The current gallery, art, and wordmark are editable draft material
  for the owner's upcoming references. Company profile and replacement corpus
  work follow a separate discussion around real companies. The
  [current gate](/workspace/reviews/phase-3-frontend-cleanup/verification/report.json)
  and [render comparison](/workspace/reviews/phase-3-frontend-cleanup/render-comparison.json)
  record this cleanup.
- **Review entry:** Start at `/` and inspect the existing candidate. The
  earlier treatment URLs and bookmark redirects belong to historical evidence.
  Revision 7 acceptance covers the named anchors, `/console` and retirement of
  the old previews.
  See the [scroll recording](/workspace/reviews/phase-3-connected/scroll-review.mp4) and
  [candidate audit](/workspace/reviews/phase-3-connected/ponytail-candidate-audit.md).
- **Current design and interaction:** Type-led opening and visible Agents,
  Results and How it’s built links. Wordmark responds locally to the pointer.
  Spider Explore goes to the gallery. The quiet first scroll precedes a
  sphere of 25 original work images. Desktop mouse movement rotates the sphere and
  independent tile activation brings the image forward and opens the saved
  dossier. The same five roles remain accessible without motion.
  [Clip study](WEBSITE_REFERENCE_STUDY.md#orbit-sphere-and-moss-island)
- **Verification:** Ponytail baseline and code audits, React specialist review,
  Hallmark custom check and build-design comparisons are in the audit.
  The compiled gate found a two-worker seed race. The startup empty check and
  replacement now run together inside a SQLite transaction. The retest is recorded
  in the [six-lane report](/workspace/reviews/phase-3-connected/final-verification/report.json) and
  backend checklist. All technical lanes passed
  after the fix.
- **Backend gap:** `P3-GAP-01` was found in Phase 3 compiled-app verification.
  The repair is in the [Phase 3 contract](MARKETING_OS_BLUEPRINT_PLAN.md#phase-3-backend-gap-p3-gap-01).
  Targeted and cumulative Phase 1 through Phase 3 checks passed, and the
  backend gap register records
  the gap as verified.
- **M1 evidence on the current baseline:** Four connected-foundation
  development browser tests and nine targeted geometry/agent-example unit
  tests passed. Chromium exercised pointer guides, wheel hold and reverse,
  explicit dossier open/close, focus return, reduced motion and the review
  drawer in the separate storyboard. The storyboard does not change the
  live app or establish its new visual acceptance.
- **M2 evidence:** 58 frontend unit tests and nine focused browser tests in
  each of development and compiled Flask modes passed. Build and lint
  completed with existing warnings. The wheel geometry and saved catalog
  stay as the baseline for M3.
- **Repository cleanup:** Gallery components and assets are named by feature.
  The public catalog contains five illustrative examples. The starter corpus
  replaces the managed scrape in both fresh and existing installations.
  Historical working notes and raw captures are in the private workspace
  archive at `/workspace/reviews/marketing-os-private/`.
- **Resume:** Review the actual walkthrough for the quiet section glide,
  mouse movement with buttons released, selected-image pull-forward, dossier, return and results release.
  Resolve owner visual feedback in Phase 3 and repeat the affected checks.
  The existing four-phase explanation sequence and Phase 10 corpus replacement
  keep their assigned scopes.
- **Next phase:** Phase 4 follows a passing Phase 3 technical gate and recorded
  owner acceptance. Reconcile its requirements in all three specs before build.
