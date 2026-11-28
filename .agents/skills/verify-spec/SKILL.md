
---
name: verify-spec
description: Independently verifies a completed implementation against its specification in specs/, AGENTS.md, acceptance criteria, and project standards. Marks the specification as COMPLETED only after all mandatory verification checks pass.
---

# Verify Specification

## Objective

Independently verify that a task has been implemented
correctly according to its specification.

Mark the specification status as COMPLETED only when
all mandatory requirements and verification checks pass.

## Step 1: Gather Context

1. Read the root AGENTS.md thoroughly.
2. Read applicable directory-level AGENTS.md files.
3. Locate the task specification in specs/.
4. Read the complete specification.
5. Understand the requirements, technical design,
   implementation plan, constraints, and acceptance criteria.
6. Inspect the relevant implementation and Git diff.
7. Identify all files affected by the implementation.

If multiple specifications match the task, ask the
user to identify the intended specification.

Do not rely solely on the implementation agent's
summary or completion claims.

## Step 2: Verify Implementation

### Requirement Verification

- Verify every functional requirement.
- Verify every non-functional requirement.
- Confirm that all requested functionality exists.
- Identify missing or partially implemented requirements.
- Confirm that no unauthorized scope changes were made.

### Architecture Verification

- Verify compliance with AGENTS.md.
- Check adherence to the specified technical design.
- Verify component responsibilities and interfaces.
- Check dependency usage and configuration changes.
- Identify unnecessary abstractions and duplicate logic.
- Confirm consistency with existing project patterns.

### Code Quality Verification

Inspect the implementation for relevant:

- Logic errors
- Security vulnerabilities
- Missing input validation
- Improper error handling
- Resource leaks
- Concurrency issues
- Incorrect asynchronous operations
- Hardcoded secrets
- Unnecessary complexity
- Backward compatibility issues

Focus on issues relevant to the specified task.

### Edge Case Verification

Verify the edge cases and failure scenarios defined
in the specification.

Check that failures are handled predictably and
do not introduce unintended side effects.

### Acceptance Criteria Verification

Evaluate every acceptance criterion independently.

Assign one of the following statuses:

- PASS: Verified with concrete evidence.
- FAIL: Implementation does not satisfy the criterion.
- BLOCKED: Required environment, access, or dependency
  is unavailable.
- NOT VERIFIED: Insufficient evidence to determine status.

Never mark a criterion PASS based only on its
implementation checklist status.

## Step 3: Execute Validation Checks

Run applicable commands defined in the specification
and AGENTS.md.

These may include:

- Unit tests
- Integration tests
- Regression tests
- Linting
- Type checking
- Build validation
- Manual verification

Record the commands executed and their actual results.

Identify existing failures separately from failures
introduced by the current implementation when possible.

Do not:

- Claim tests passed without executing them.
- Skip mandatory checks silently.
- Modify tests to make the implementation pass.
- Weaken requirements or acceptance criteria.
- Execute destructive commands without authorization.

If a mandatory check cannot be executed, report it
as BLOCKED.

## Step 4: Update Specification

Update the original specification file.

Preserve its requirements, scope, technical design,
and acceptance criteria.

Update implementation and acceptance criteria
checkboxes only where completion is supported
by concrete evidence.

Replace or update the Verification Report section
using the following structure.

## Verification Report

### Summary

- Status: <PASSED | FAILED | BLOCKED>
- Verified On: <YYYY-MM-DD>
- Requirements Passed: <passed>/<total>
- Acceptance Criteria Passed: <passed>/<total>
- Tests Passed: <passed>/<total>
- Blocking Issues: <count>

### Acceptance Criteria Results

| ID | Status | Evidence |
|----|--------|----------|
| AC-01 | PASS | File, test, or observed result |
| AC-02 | FAIL | Description of failure |

### Validation Results

| Check | Command | Result |
|-------|---------|--------|
| Unit Tests | <command> | PASS |
| Integration Tests | <command> | PASS |
| Linting | <command> | PASS |

### Issues Found

For each issue, include:

- Issue ID
- Severity: CRITICAL, HIGH, MEDIUM, or LOW
- Related requirement or acceptance criterion
- File path and line number
- Expected behavior
- Actual behavior
- Recommended fix
- Blocking: YES or NO

If no issues exist, explicitly state that no
issues were identified within the verified scope.

### Verification Limitations

Document unavailable environments, skipped optional
checks, and other relevant verification limitations.

### Final Verdict

Provide a concise explanation of the verification
outcome and any required next steps.

## Step 5: Update Task Status

Update the Status field in the specification metadata
according to the verification outcome.

### COMPLETED

Set Status: COMPLETED only when:

- All mandatory requirements are satisfied.
- All mandatory acceptance criteria pass.
- All required validation checks pass.
- No blocking defects remain.
- Implementation complies with AGENTS.md.
- No unauthorized scope changes exist.

### FAILED

Set Status: FAILED when:

- Any mandatory requirement is not satisfied.
- Any mandatory acceptance criterion fails.
- Required tests fail.
- Blocking implementation defects exist.

### BLOCKED

Set Status: BLOCKED when:

- Required checks cannot be executed.
- Missing dependencies prevent verification.
- Required environments or permissions are unavailable.
- Available evidence is insufficient to verify completion.

If confirmed failures and blockers both exist,
use FAILED and document the blockers separately.

Never mark a task COMPLETED when mandatory
verification checks remain unresolved.

## Step 6: Return Verification Summary

Report the following to the user:

- Specification path
- Final task status
- Acceptance criteria passed
- Validation results
- Issues discovered
- Required fixes, if any

## Re-Verification

When verifying a previously FAILED or BLOCKED task:

1. Read the previous verification report.
2. Inspect changes made since the previous verification.
3. Re-evaluate failed or blocked acceptance criteria.
4. Re-run affected checks and required regression tests.
5. Confirm previously passing requirements still hold.
6. Update the verification report and task status.

## Rules

- Act as an independent verifier, not an implementer.
- Do not modify application source code.
- Do not modify tests to bypass failures.
- Do not change specification requirements.
- Do not weaken acceptance criteria.
- Do not fabricate evidence or test results.
- Do not approve incomplete implementations.
- Report concrete, actionable issues.
- Modify only the target specification to record results.
- Mark COMPLETED only after successful verification.
