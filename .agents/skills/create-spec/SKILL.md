
---
name: create-spec
description: Creates an implementation-ready specification for a user-provided task by analyzing AGENTS.md, project architecture, and the relevant codebase. Use when planning a new feature, bug fix, refactor, or implementation task.
---

# Create Specification

## Objective

Transform the user-provided task into a clear, actionable,
and testable specification that an implementation agent
can execute independently.

Save the specification at:

specs/<task_name>.md

Use a descriptive snake_case task name.

## Step 1: Gather Context

1. Read the root AGENTS.md thoroughly.
2. Read applicable directory-level AGENTS.md files.
3. Understand the task and its expected outcome.
4. Inspect relevant parts of the existing codebase.
5. Identify existing components, dependencies, interfaces,
   architectural patterns, and reusable functionality.
6. Review relevant documentation and existing tests.
7. Identify ambiguities, constraints, risks, and dependencies.

Do not assume the existence of files, functions, services,
or dependencies without inspecting the repository.

Ask for clarification only when missing requirements
materially affect implementation.

## Step 2: Create Specification

Create the specs/ directory if it does not exist.

Generate the specification using the following structure.

# <Task Title>

## Metadata

- Task: <task_name>
- Status: PENDING
- Created: <YYYY-MM-DD>
- Dependencies: <Dependencies or None>

## 1. Objective

Describe the problem, purpose, and expected outcome.

## 2. Current State

Describe the relevant existing implementation and
its limitations.

Reference actual files, functions, classes, and
components where applicable.

## 3. Scope

### In Scope

Define what must be implemented.

### Out of Scope

Define what must not be implemented or modified.

## 4. Requirements

### Functional Requirements

Assign a unique ID to each requirement.

- FR-01: <Requirement>
- FR-02: <Requirement>

### Non-Functional Requirements

Include relevant requirements for security,
performance, reliability, maintainability,
compatibility, and error handling.

- NFR-01: <Requirement>

Every requirement must be specific and testable.

## 5. Technical Design

Describe the proposed implementation approach.

Include relevant:

- Architecture and component responsibilities
- Data flow
- API contracts
- Function and class interfaces
- Database schema changes
- State management
- Dependencies and configuration changes

Follow existing project patterns.

Avoid unnecessary abstractions or overengineering.

## 6. File-Level Changes

| File Path | Action | Description |
|-----------|--------|-------------|
| path/to/file | MODIFY | Expected changes |

Allowed actions: CREATE, MODIFY, DELETE.

Clearly distinguish existing files from proposed files.

## 7. Implementation Plan

Provide an ordered implementation checklist.

- [ ] Step 1: <Action>
- [ ] Step 2: <Action>
- [ ] Step 3: <Action>

Each step must be actionable and have a clear outcome.

Respect dependencies between implementation steps.

## 8. Edge Cases and Failure Handling

Identify relevant edge cases, invalid inputs,
failure scenarios, and expected behavior.

Consider external service failures, database failures,
timeouts, concurrency, and resource constraints
where applicable.

## 9. Testing Strategy

Specify the required:

- Unit tests
- Integration tests
- Regression tests
- Manual verification

Include actual repository-specific commands for
testing, linting, type checking, and building
where applicable.

Define any proposed tests that do not yet exist.

## 10. Acceptance Criteria

Define measurable acceptance criteria with unique IDs.

- [ ] AC-01: <Expected behavior>
- [ ] AC-02: <Expected behavior>

Map every mandatory requirement to at least one
acceptance criterion.

## 11. Constraints

Document relevant constraints from AGENTS.md,
user instructions, and existing architecture.

Specify backward compatibility, security, and
dependency restrictions where applicable.

## 12. Assumptions and Risks

Document assumptions, unresolved dependencies,
technical risks, and proposed mitigations.

Do not silently treat assumptions as confirmed facts.

## 13. Verification Report

- Status: NOT VERIFIED
- Verified On: N/A
- Evidence: N/A
- Issues: N/A

This section will be updated by the verify-spec skill.

## Step 3: Specification Quality Check

Before saving the specification, ensure that:

- All user requirements are covered.
- The specification complies with AGENTS.md.
- Existing files and symbols are verified.
- Technical decisions follow existing architecture.
- Implementation steps are complete and ordered.
- Acceptance criteria are measurable and testable.
- Relevant edge cases are addressed.
- Testing requirements are sufficient.
- No unrelated features are introduced.
- No unnecessary dependencies are introduced.

Resolve specification defects before finalizing.

## Step 4: Deliver Specification

Save the specification at specs/<task_name>.md.

Do not overwrite an existing specification without
explicit authorization.

Return a concise summary containing:

- Specification path
- Task objective
- Implementation scope
- Important assumptions or blockers

## Rules

- Do not implement the task.
- Do not modify application source code.
- Do not install dependencies.
- Do not fabricate repository details.
- Keep the specification proportional to task complexity.
- Treat the specification as the implementation contract.
- Prefer existing project conventions over new patterns.
- Leave the task status as PENDING.
- Omit irrelevant technical sections for simple tasks.
