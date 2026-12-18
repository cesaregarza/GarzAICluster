# Valley Table menu import

`import_menus.py` merges operator-reviewed Baton menu posts into a copy of the
public Valley Table snapshot. It is an offline tool that uses only the Python
3.11 standard library. It never touches the network or credentials. The Helm
chart ignores this folder, so it never ships with the site.

```sh
python3 helm/mcallen/research/import_menus.py --db PRIVATE.db \
    --conversation THREAD --selection APPROVED.json \
    --base snapshot.json --out new.json
```

## Workflow

1. Take a private copy of the board database. The importer opens it read only
   with `mode=ro`, `PRAGMA query_only=ON` and one explicit read transaction.
2. The research operator reconciles launch receipts, authors, source pages and
   independent checks, then writes the private selection file. Each entry is
   exactly `{"id": ..., "sha256": ..., "items": [...]}` with the post id, the
   lowercase SHA-256 of the raw UTF-8 post text and the zero-based indices of
   the approved dishes.
3. Run the importer against the current `site/data.json` as the base and a new
   output path. It refuses to write if any input fails a check, and it never
   overwrites an existing file or one of its inputs.
4. Inspect every selected source page and the diff of the new snapshot.
5. Copy the reviewed output over `site/data.json` in a pull request and run
   `python3 -B -m unittest discover -s helm/mcallen/tests` there.

Keep the database and selection file out of the repository.

## Checks

Every selected post must exist in the named thread and match its digest. A
missing post and a post in another thread get the same refusal. Its text must
be a strict JSON object of kind `menu.v1` with a known restaurant id, an allowed
channel, an allowed source link and a list of dishes. Every dish in the post is
validated, not only the selected ones. Dish names allow Unicode letters and
ordinary punctuation up to 110 characters, and refuse control characters,
markup, links, bare domains, mentions, emails and instruction text, also in
fullwidth or other NFKC forms. Prices are USD from 0.01 to 500 with at most two
decimals, or null. Post prices are read as exact decimals, so extra digits are
refused rather than rounded. A missing price becomes null. A post `method` may
be one allowed name, a nonempty list of distinct allowed names, null or absent.

Source links must be plain `https` links on a public DNS name with no port,
credentials, percent encoding, query or fragment. The only exceptions are
`#page=N` on a PDF and the `category` and `id` selectors on Logan's Roadhouse
location menu pages.

Refusals name the selection number and the reason. They never repeat post
text, ids or thread names.

## Merge rules

- Posts are grouped by restaurant, source and channel. Within a group the
  latest UTC post day wins and older posts are reported as superseded.
- Dishes from the same day are merged in post time order. Repeats that differ
  only in case or spacing are dropped when price and the set of methods agree
  and refused when they disagree. Method order does not count.
- Each group replaces only the matching source and channel entry in that
  restaurant's `menus` array. Other sources and every other field stay as they
  were. A base entry with a later day than the new post is refused.
- `updated` moves forward to the latest accepted post day and never back. No
  service date, activity or headline price changes.
- Rerunning the same selection on its own output gives identical bytes.

## Public projection

Each `menus` entry holds only `source`, `channel`, `checked` and `items`, and
each item holds only `dish`, `price` and `methods`. `methods` is always a list
of distinct allowed names in post order, empty when unknown, for example
`{"dish":"Smoked Wings Full","price":12,"methods":["smoked","fried"]}`. The
base must already use this form. No post text, message id, thread name, author
or post time reaches the snapshot. Output uses the existing compact layout with
one restaurant per line, `]}` closing the last line and one trailing newline.
It must stay under 620000 bytes so the data ConfigMap stays small.
