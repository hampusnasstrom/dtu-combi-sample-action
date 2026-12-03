# Combinatorial Sample Action

A single-context domain model for converting deposition and measurement records into **Combinatorial samples**.

## Language

**Combinatorial library**:
A library of related deposition positions and samples, identified by a **Laboratory identifier**.

**Combinatorial sample**:
One generated sample at a specific position within a **Combinatorial library**.

**Laboratory identifier**:
The identifier used to associate deposition, cleaving, EDX, and generated **Combinatorial sample** records.

**Cleaved library**:
A child **Combinatorial library** derived from a parent **Combinatorial library** by library cleaving.

**Deposition record**:
A sputtering or rapid thermal processing record that provides process parameters for a **Combinatorial library**.

**EDX measurement**:
A measurement entry containing composition and thickness results for one or more **Combinatorial libraries**.

**Source record**:
The NOMAD entry that supplied information used to generate a **Combinatorial sample**.
