---
name: sequence-structure
description: Inspect recorded sequence and coordinate artifacts and resolve residue identities.
license: Apache-2.0
---
Identify chain, deposited model and numbering convention before comparing a position across records. Preserve author chain, label chain, author residue, insertion code and sequence position independently. Distinguish missing coordinates from a deletion. State assembly, alternate conformation and method when these affect an observation. Limit conclusions about function or binding to supporting evidence.

Tools and packages: inspect FASTA and PDB/mmCIF artifacts in the local viewers. Use a recorded Python or R calculation for a geometric measurement. For a researcher-requested structure job, identify the public sequence and precomputed MSA uploads, the MSA source, model identifier, exact weights digest and wall-time limit. The researcher can freeze them with `bq compute plan` and use the resulting job ID for submit, inspect, cancel and collect. After a lost receipt reconcile that same ID. Attach the collected CIF and confidence file to a session for the structure viewer. Compare repeats with `bq compute compare`. Report prediction confidence and measured experimental support separately. A missing GPU, worker, verified weight file or permission is a recorded limitation.

Data license and limits: record the terms attached to each dataset or publication. The Skill license covers these instructions. Project data retain their own access and reuse conditions. Mark missing metadata as unknown.
