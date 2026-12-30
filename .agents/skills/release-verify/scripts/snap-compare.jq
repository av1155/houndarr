# Compare two rvdb.py snapshots of one database: BEFORE and AFTER an upgrade, rollback or dry run.
#   jq -n --slurpfile a BEFORE.json --slurpfile b AFTER.json -f snap-compare.jq
# Add --slurpfile fresh FRESH.json (a new database at AFTER's version) to compare AFTER's
# structure with a fresh install's as well. Every difference it lists needs an explanation.
# difference_count sums the table, index, trigger, view, settings and instance differences;
# seq_changed, orphans and integrity are reported apart. vs_fresh.definitions_differ compares each
# table's column and constraint definitions as sets, so columns an ALTER TABLE put in another
# order don't count there, and a wrong default or a missing CHECK does.
# ALTER TABLE ... RENAME stores the table's name in quotes, so quotes don't count either.
def sqln: if . == null then null else gsub("[\\s\"]"; "") | ascii_downcase end;
def definitions:
  .[index("(") + 1:rindex(")")]
  | reduce (split("")[]) as $c ({depth: 0, cur: "", out: []};
      if $c == "," and .depth == 0 then .out += [.cur] | .cur = ""
      else .cur += $c | .depth += ({"(": 1, ")": -1}[$c] // 0) end)
  | .out + [.cur];
def colnames: [.[] | .[1]];
def byname: map({key: .name, value: (.sql | sqln)}) | from_entries;
def structure($s):
  {
    tables: ($s.tables | map_values({columns: (.columns | colnames), sql: (.sql | sqln)})),
    indexes: ($s.indexes | byname),
    triggers: ($s.triggers | byname),
    views: (($s.views // []) | byname)
  };
def objdiff($x; $y):
  {
    added: (($y | keys) - ($x | keys)),
    removed: (($x | keys) - ($y | keys)),
    changed: [($x | keys[]) as $k | select(($y | has($k)) and $x[$k] != $y[$k]) | $k]
  };
def table_change($x; $y):
  ($x.columns | colnames) as $xc | ($y.columns | colnames) as $yc
  | {
      count: [$x.count, $y.count],
      rows_same: ($x.sha == $y.sha),
      columns_added: ($yc - $xc),
      columns_removed: ($xc - $yc),
      column_order_same: (($xc | map(select(IN($yc[])))) == ($yc | map(select(IN($xc[]))))),
      sql_same: (($x.sql | sqln) == ($y.sql | sqln)),
      foreign_keys_same: ($x.foreign_keys == $y.foreign_keys)
    };
($a[0]) as $A | ($b[0]) as $B |
({
  integrity_after: $B.integrity,
  foreign_key_check_after: $B.foreign_key_check,
  orphans: {before: $A.orphans, after: $B.orphans},
  tables: objdiff($A.tables; $B.tables),
  changed_tables: [
    ($B.tables | keys[]) as $t
    | select(($A.tables | has($t)) and $A.tables[$t] != $B.tables[$t])
    | {table: $t} + table_change($A.tables[$t]; $B.tables[$t])
  ],
  unchanged_tables: [($B.tables | keys[]) as $t | select(($A.tables | has($t)) and $A.tables[$t] == $B.tables[$t]) | $t],
  indexes: objdiff($A.indexes | byname; $B.indexes | byname),
  triggers: objdiff($A.triggers | byname; $B.triggers | byname),
  views: objdiff(($A.views // []) | byname; ($B.views // []) | byname),
  seq_changed: [($B.seq | keys[]) as $k | select($A.seq[$k] != $B.seq[$k]) | {table: $k, before: $A.seq[$k], after: $B.seq[$k]}],
  settings: (($A.settings // {}) as $sa | ($B.settings // {}) as $sb | {
    added: [$sb | to_entries[] | select(.key as $k | $sa | has($k) | not)],
    removed: [$sa | keys[] | select(. as $k | $sb | has($k) | not)],
    changed: [$sb | to_entries[] | select(.key as $k | ($sa | has($k)) and $sa[$k] != .value) | {key, before: $sa[.key], after: .value}]
  }),
  instance_ids: {before: [($A.instances // [])[].id], after: [($B.instances // [])[].id]},
  instance_diffs: [
    ($B.instances // [])[] as $bi
    | (($A.instances // [])[] | select(.id == $bi.id)) as $ai
    | {
        id: $bi.id,
        name: $bi.name,
        changed: [($ai | keys[]) as $k | select(($bi | has($k)) and $ai[$k] != $bi[$k]) | {k: $k, before: $ai[$k], after: $bi[$k]}],
        added: [($bi | keys[]) as $k | select($ai | has($k) | not) | {k: $k, after: $bi[$k]}],
        removed: [($ai | keys[]) as $k | select($bi | has($k) | not) | {k: $k, before: $ai[$k]}]
      }
    | select(.changed != [] or .added != [] or .removed != [])
  ]
}
| .difference_count = ([
    .tables.added, .tables.removed, .changed_tables,
    .indexes.added, .indexes.removed, .indexes.changed,
    .triggers.added, .triggers.removed, .triggers.changed,
    .views.added, .views.removed, .views.changed,
    .settings.added, .settings.removed, .settings.changed, .instance_diffs
  ] | map(length) | add))
+ (if $ARGS.named | has("fresh") then
    ($ARGS.named.fresh[0]) as $F | structure($B) as $sb | structure($F) as $sf
    | {
        vs_fresh: {
          tables: objdiff($sf.tables; $sb.tables),
          column_lists_differ: [
            ($sf.tables | keys[]) as $t
            | select(($sb.tables | has($t)) and $sf.tables[$t].columns != $sb.tables[$t].columns)
            | $sf.tables[$t].columns as $f | $sb.tables[$t].columns as $c
            | ([range(0; [($f | length), ($c | length)] | min)] | map(select($f[.] != $c[.])) | first) as $d
            | {table: $t, fresh: $f, this: $c, same_names: (($f | sort) == ($c | sort)),
               only_fresh: ($f - $c), only_this: ($c - $f), order_differs_from: $d,
               this_from_there: (if $d == null then [] else $c[$d:] end)}
          ],
          table_sql_differs: [($sf.tables | keys[]) as $t | select(($sb.tables | has($t)) and $sf.tables[$t].sql != $sb.tables[$t].sql) | $t],
          definitions_differ: [
            ($sf.tables | keys[]) as $t
            | select(($sb.tables | has($t)) and $sf.tables[$t].sql != $sb.tables[$t].sql)
            | ($sf.tables[$t].sql | definitions) as $f | ($sb.tables[$t].sql | definitions) as $c
            | {table: $t, only_fresh: ($f - $c), only_this: ($c - $f)}
            | select(.only_fresh != [] or .only_this != [])
          ],
          indexes: objdiff($sf.indexes; $sb.indexes),
          triggers: objdiff($sf.triggers; $sb.triggers),
          views: objdiff($sf.views; $sb.views),
          settings_keys: {
            only_fresh: ((($F.settings // {}) | keys) - (($B.settings // {}) | keys)),
            only_this: ((($B.settings // {}) | keys) - (($F.settings // {}) | keys))
          }
        }
      }
  else {} end)
