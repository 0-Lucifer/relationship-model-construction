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

2. **Start Neo4j and set the connection.** The connection settings are constants at the top of three files. Change them to match your Neo4j instance, including your own password:

   | File | Constants |
   |---|---|
   | `app.py` | `NEO4J_URI`, `NEO4J_USER`, `NEO4J_PASS`, `NEO4J_DB` |
   | `neo4j_import.py` | `URI`, `USERNAME`, `PASSWORD`, `DATABASE` |
   | `validate_data.py` | `NEO4J_URI`, `NEO4J_USER`, `NEO4J_PASS`, `NEO4J_DB` |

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

5. **Run the app.**

   ```bash
   python app.py
   ```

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

These were measured on a local machine with the full dataset loaded: 5,130,495 citizens and 10,161,934 relationships. Times are warm medians.

| Operation | Time |
|---|---|
| Search by NID prefix | 13.0 ms |
| Citizen profile | 13.8 ms |
| Relationship, 2 / 3 / 4 hops | 22.6 / 26.7 / 37.6 ms |
| Inheritors (28 children) | 29.6 ms |
| Birth audit (7 children) | 30.2 ms |
| Family tree, typical (20–37 people) | 44–48 ms |
| Family tree, large (83–97 people) | 86–90 ms |
| Name search, no match | 2,894 ms |

Across 20 sampled trees the app produced 22 distinct relationship labels, and every known test pair was labelled correctly.

## Known limitations

- **Name search reads every record.** It uses `CONTAINS` without a full-text index, so a search with no match takes about 3 seconds. A Neo4j full-text index on `full_name` would fix this.
- **The birth audit cannot flag anything in the current data.** The generator gives every child a birthday of 15 June with whole-year gaps, so the smallest non-zero gap is 365 days. The same cause makes same-day "twins" too common (11.3% of consecutive sibling pairs).
- **This is a local research prototype.** The connection settings are hardcoded in three files, Flask runs with `debug=True`, and there is no authentication or rate limiting. Do not expose it to the internet as it is.

## License

MIT. See [LICENSE](LICENSE).
