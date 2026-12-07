# Relationship Model Construction

**An approach to stop duplication and construct a family relationship model based on national identity.**

This app stores Bangladeshi National ID (NID) records as a graph in Neo4j and builds any citizen's family from them. Search by NID or name. You then see that person's family as an interactive graph and as a full relationship table, and you can ask how any two citizens are related.

> **All data is synthetic.** A generator script invents about 5.13 million citizens across four generations. No real person's records are used or included.

## Features

- **Family tree.** Shows ancestors and descendants on both sides (up to 10 levels), full and half siblings, spouses, co-wives and step-parents, drawn as a D3 force-directed graph.
- **Relationship table.** Lists every relative found, including uncles, aunts, cousins, nephews and nieces, grouped by father's side, mother's side and the direct line.
- **Relationship finder.** Takes two NIDs and returns the shortest path between them with a plain label such as `Cousin`, `Half-Brother` or `Step-Mother`.
- **Multiple marriages.** A Muslim man may have up to four wives. Children of different wives are labelled half-siblings.
- **Inheritors.** Lists all children of a citizen, ordered by date of birth.
- **Birth audit.** Lists a couple's children by date of birth and flags any two births less than 270 days apart. Same-day births count as twins and are not flagged.
- **Data validation.** `validate_data.py` runs 12 read-only checks that the stored data follows the generation rules.

## How it works

```
Nid_data_create.py ──► Nid_data_create.csv ──► neo4j_import.py ──► Neo4j ──► app.py (Flask) ──► browser (D3.js)
    generator           ~5.13M rows, 1.1 GB      nodes + edges      graph DB     JSON API          static/js/app.js
```

The CSV is the source of truth. Neo4j holds a queryable copy of it, Flask serves a JSON API over that copy, and the browser draws the result. Every query starts from an indexed NID, so response time depends on the size of the family, not the size of the database.

## Requirements

- Python 3 with `flask` and `neo4j`
- Neo4j 5 (4.4 or later should also work), Desktop or Server
- About 1.1 GB of free disk space for the generated CSV, plus space for the Neo4j database

The frontend has no build step. D3 v7 is included in `static/vendor/`, so the app runs without an internet connection (only the web fonts come from a CDN, and the page falls back to system fonts without them).

## Setup

1. **Clone the repository and install the dependencies.**

   ```bash
   git clone https://github.com/0-Lucifer/relationship-model-construction.git
   cd relationship-model-construction
   pip install flask neo4j
   ```

2. **Start Neo4j and store its password.** The password is not kept in the code. Either set the `NEO4J_PASSWORD` environment variable, or run this once and type it in:

   ```bash
   python access.py init              # writes instance/config.json (git-ignored)
   ```

   The other connection settings (URI, user, database) are constants at the top of `app.py`, `neo4j_import.py` and `validate_data.py`.

   The defaults point to a local Neo4j on port 7687, user `neo4j`, database `neo4j`. `app.py` uses `neo4j://127.0.0.1:7687` on purpose. On Windows, `localhost` tries IPv6 (`::1`) first and Neo4j listens on IPv4 only, so every new driver connection waits about 2 seconds before falling back (measured: 2,068 ms against 7 ms).

3. **Generate the data.** The dataset is not in the repository because it is about 1.1 GB. Create it with:

   ```bash
   python Nid_data_create.py          # writes Nid_data_create.csv
   ```

   NIDs are random, so each run produces a different set.

4. **Import it into Neo4j.**

   ```bash
   python neo4j_import.py             # pass 1: citizens, pass 2: relationships
   ```

   The importer uses `MERGE` and a unique constraint on `nid`, so running it again does not create duplicates.

5. **Create a sign-in account and run the app.** Every API call needs a signed-in user with one of three roles: `registrar` (sees whole records), `auditor` (no BRN, blood group, religion or addresses) or `viewer` (also no exact birth date, no inheritors or audit, and search by complete NID only).

   ```bash
   python access.py add-user alice registrar   # asks for a password (10+ characters)
   python app.py
   ```

   Every request is written to `instance/access.log`; `python access.py verify-log` checks that no line was edited or removed. Set `BDCL_DEBUG=1` to turn the Flask debugger on for local development.

   Then open **http://127.0.0.1:5000**. On Windows, use `127.0.0.1` rather than `localhost`. `localhost` tries IPv6 (`::1`) first, the Flask development server listens on IPv4 only, and every request then waits about 2 seconds before falling back.

   The UI has five views, each with its own link, so the browser's back and forward buttons work and a result can be bookmarked or shared:

   | View | Link |
   |---|---|
   | Overview | `/#/` |
   | Family Explorer | `/#/explore/<nid>` |
   | Relationship Finder | `/#/relationship/<nid1>/<nid2>` |
   | Inheritors | `/#/inheritors/<nid>` |
   | Birth Audit | `/#/audit/<father_nid>/<mother_nid>` |

6. **Optional: check the data.**

   ```bash
   python validate_data.py            # read-only, takes about a minute
   ```

### Adding multiple marriages to an existing dataset

`inject_multiple_marriages.py` adds multiple-marriage families to an existing CSV without regenerating it, and writes the changed rows to `polygamy_delta.csv`. To load only those rows:

```bash
python neo4j_import.py polygamy_delta.csv
```

This works only when the full dataset is already in Neo4j.

## Project layout

| Path | Purpose |
|---|---|
| `app.py` | Flask backend: API endpoints and all relationship-labelling logic |
| `Nid_data_create.py` | Synthetic data generator; holds the generation rules |
| `neo4j_import.py` | Loads a CSV into Neo4j (takes an optional CSV file name) |
| `inject_multiple_marriages.py` | Adds multiple-marriage families to an existing CSV and writes a delta file |
| `validate_data.py` | Read-only checks that the data in Neo4j follows the rules |
| `access.py` | Sign-in, roles, field masking, rate limits and the hash-chained access log |
| `experiments/` | Scripts behind the evaluation: PostgreSQL baseline, classifier validation against ground truth, planted-error audit test, access-policy test |
| `templates/index.html` | The app shell: top bar and the five views |
| `static/js/app.js` | Routing, search, graph rendering, relationship table, finder, inheritors and birth audit |
| `static/css/style.css` | Styling (dark violet theme) |
| `static/vendor/d3.v7.min.js` | D3 v7, served locally |
| `districts.json`, `names.json` | District weights and codes, and religion-specific name pools for the generator |

## Data model

**CSV columns (15):** `nid, brn, full_name, gender, blood_group, dob, religion, father_name, mother_name, father_nid, mother_nid, spouse_nid, perm_address, pres_address, is_migrated`

**Graph:**

- Nodes: `(:Citizen {nid, brn, full_name, gender, blood_group, dob, religion, perm_address, pres_address})`, unique on `nid`
- Relationships: `(child)-[:HAS_FATHER]->(father)`, `(child)-[:HAS_MOTHER]->(mother)`, and `MARRIED_TO` between spouses

**Generations.** Each generation is born to couples from the one before it. The marriage rate is the share of men in the parent generation who marry.

| Generation | Born | Parent generation's marriage rate | Children per couple |
|---|---|---|---|
| 1 (founders, about 782,500 people, no recorded parents) | 1920–1940 | – | – |
| 2 | 1945–1965 | 90% | 4–8 |
| 3 | 1970–1985 | 80% | 2–6 |
| 4 | 1990–2015 | 60% | 1–4 |

Ancestry only goes as deep as the generations allow. A founder has no recorded parents, and only a Generation 4 citizen has great-grandparents.

## Design decisions

### Multiple marriages

Multiple wives are stored in the single `spouse_nid` column, separated by pipes (`W1|W2|W3`). Each wife keeps one husband NID. The importer splits on `|` and creates one `MARRIED_TO` edge per wife. The rates are set in `Nid_data_create.py` by `POLYGYNY = {'2': 0.08, '3': 0.03, '4': 0.01}`.

### Relationship labelling

`get_family_tree` collects the person's neighbourhood from Neo4j. `_compute_all_relationships` then walks it breadth-first from the searched person and names each relative with `_label_from_path`. Marriage-based roles (co-wife, step-parent, half-sibling) are checked first by `_marriage_label`, which looks at the order of the hops. A parents map (`{nid: {father, mother}}`) is what separates full siblings from half siblings, and step-parents from in-laws.

Every other name comes from `_kinship_label`, which reads the order of the hops, not just how many of each kind there are. A blood relative is named only when the path climbs straight up and then straight down. An in-law is named only when the path matches one of the exact sequences in `_MARRIAGE_SHAPES`. Any other path gets a generic description such as `Related (1 gen up, 2 gen down, 1 marriage link)`. An earlier version counted hops, and it called a child's spouse's parent a brother-in-law, because that path has the same three hops as a spouse's sibling in a different order.

### The graph and the table show different sets

The graph shows close family only: the direct line up and down, siblings, spouses, co-wives and step-parents. Uncles, aunts, cousins, nephews and nieces are fetched but kept off the graph by the `GRAPH_HIDE` pattern in `app.js`. They appear in the relationship table. This keeps large trees readable. In a typical Generation 3 tree of 37 people, 14 are drawn.

### No in-laws

In-laws are left out on purpose. The query that expands marriages follows only the searched person's own spouses and parents. That finds co-wives and step-parents but never in-laws.

### Visual encoding

- Edges point from parent to child. `HAS_FATHER` is solid blue, `HAS_MOTHER` is solid pink, and `MARRIED_TO` is a curved gold dash-dot line with a ♥.
- Node fill shows gender (blue or pink). The searched person is purple and spouses are gold.
- An outer ring shows the relationship: white for the searched person, gold for a spouse, green for a full sibling, dashed cyan for a half sibling, dashed orange for a step relative, rose for a co-wife. A `⚭N` badge marks anyone married more than once.
- The layout is layered by generation. It is settled before the first frame is drawn, so a tree appears in place instead of drifting into position. Hovering over a node dims everything not connected to it. Clicking a relative re-centres the tree on them, and the people who stay on screen slide to their new places.

## API

All endpoints use `GET` and return JSON.

| Endpoint | Returns |
|---|---|
| `/api/stats` | `{citizens, relationships}`: the live record counts shown on the overview |
| `/api/citizen/<nid>` | One citizen's record |
| `/api/family-tree/<nid>` | `{root_nid, nodes, edges}`; every node carries a computed `_role` |
| `/api/relationship/<nid1>/<nid2>` | `found`, `relationship`, `detail`, `path_nodes`, `path_rels`, `path_length` |
| `/api/search?q=<text>` | Up to 20 matches: an NID prefix match if `q` is numeric, otherwise names containing `q` |
| `/api/inheritors/<nid>` | `{parent_nid, parent_name, children}`, children ordered by date of birth |
| `/api/birth-audit/<father_nid>/<mother_nid>` | The couple's shared children, with birth-gap flags and a twin count |

`/` serves the UI.

## Results

All figures come from the scripts in `experiments/`, run on one laptop against the full dataset: 5,130,495 citizens and 10,161,934 relationships.

### Neo4j against PostgreSQL

The same records were loaded into PostgreSQL 17, with indexed parent columns and a two-direction edge table. Each database ran alone in Docker with a 5 GB memory cap. Both returned the same answers for all 2,420 test inputs. The request columns are median times of one request in milliseconds from one Python client, with a warm cache. The engine columns are the time spent inside the database for one input, in microseconds.

| Operation | Neo4j request (ms) | PostgreSQL request (ms) | Neo4j engine (µs) | PostgreSQL engine (µs) |
|---|---|---|---|---|
| Citizen profile | 0.88 | 0.40 | 3.5 | 1.5 |
| Search by NID prefix | 1.21 | 0.48 | – | – |
| Inheritors | 0.98 | 0.44 | 7.9 | 5.8 |
| Birth audit | 1.00 | 0.48 | 13.0 | 7.7 |
| Family tree (10 queries) | 9.74 | 5.63 | – | – |
| Name search, no match | 1,306 | 1,709 | – | – |
| Shortest path, 2 hops | 0.94 | 0.96 | 11.6 | 113 |
| Shortest path, 12 hops | 1.26 | 2.15 | 179 | 1,078 |
| Shortest path, 20 hops | 4.37 | 16.72 | 2,494 | 14,385 |

An empty query already takes 0.38 ms through `asyncpg` and 0.76 ms through the Neo4j Python driver, so most of the request time of the short operations is spent in the client driver. PostgreSQL answered everything that stays inside one family about twice as fast per request. Inside the engine the two were within a factor of 2.4 on those operations. Neo4j searched paths about six times faster inside the engine. A single request showed that only beyond six hops, and Neo4j was 3.8 times faster at 20 hops.

The PostgreSQL path figures use a bidirectional breadth-first search written in PL/pgSQL on an integer copy of the edge table. An earlier version with text keys and temporary tables took 36 ms at 20 hops. A plain recursive query was the fastest method up to four hops, took 3.8 seconds at 12 hops and timed out at 14. With 16 concurrent clients PostgreSQL completed 14,300 profile lookups per second against 7,300 for Neo4j, and Neo4j completed 2,300 long path searches per second against 700.

These are measurements of one population size on one machine, with the client and the server on the same host. They say nothing about how either system scales.

| Script | What it does |
|---|---|
| `experiments/containers.py` | Starts and stops the two Docker databases |
| `experiments/pg_setup.py`, `experiments/pg_int_edges.py` | Load PostgreSQL and build the integer edge table |
| `experiments/bench.py` | Request times, the answer check and the empty-query floor |
| `experiments/bench_server.py` | Time inside the engine |
| `experiments/bench_concurrent.py` | Throughput with 1, 4 and 16 clients |
| `experiments/bench_stats.py` | Paired test and bootstrap intervals |
| `experiments/bench_report.py` | Prints all results as one table |

### Relationship labels

`experiments/oracle.py` works out the true relationship from the raw CSV without using Neo4j or any code from `app.py`. On 234,192 sampled lookups the hop-counting version of the labeller gave 9,252 wrong names, all of them co-parents-in-law called brother- or sister-in-law. With the order-based rules, all 166,166 lookups in 24 named classes were right and the remaining 68,026 received the generic description. Of those, 40,831 joined real relatives that the rules do not name (first cousins once removed, aunts and uncles by marriage, step-grandparents), so the labeller names 80% of the related pairs in the sample and abstains on the rest. All 59,893 expected family-tree members were returned with the right label.

### Birth audit

The dataset cannot trigger the audit, so 2,160 test households with known errors were loaded into a separate copy of the graph. The result depended on the type of error. The 270-day rule caught every duplicate dated 1 to 269 days from the original (250 of 250) and none of the 150 same-day duplicates, which it reads as twins. It caught 32 of 100 year shifts, 48 of 100 invented children and 11 of 100 mistyped dates. It also flagged some legitimate cases: twins born either side of midnight, and 59 of 100 preterm births that followed a previous birth closely. Moving the threshold does not fix this. At 210 days no preterm birth is flagged, but a quarter of the duplicates dated 31 to 269 days off are missed, and no threshold catches a same-day duplicate.

## Known limitations

- **Name search reads every record.** It uses `CONTAINS` without a full-text index, so a search with no match takes more than a second. A Neo4j full-text index on `full_name` would fix this.
- **The birth audit cannot flag anything in the current data.** The generator gives every child a birthday of 15 June with whole-year gaps, so the smallest non-zero gap is 365 days. The same cause makes same-day "twins" too common (11.3% of consecutive sibling pairs).
- **This is a local research prototype.** Access control is minimal: there is no HTTPS, no encryption at rest and no second factor, and rate limits and the access log live in one server process. Do not expose it to the internet as it is.

## License

MIT. See [LICENSE](LICENSE).
