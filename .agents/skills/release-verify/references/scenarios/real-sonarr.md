# Real Sonarr 3 and 4

| Field | Value |
|---|---|
| Id | `real-sonarr` |
| Runs | every full run, after the user's yes to start real Sonarr containers and to pull any image that is not local; without it NOT RUN, with that reason. [integrations.md](integrations.md) runs the other apps |
| Inputs from other scenarios | the user's yes, through the main session, naming the two Sonarr images |
| Port offsets | 17 for Houndarr: curl uses `$(rv_url 17)`, a browser `$(rv_bhost rs 17)` (host label `rs`). The Sonarr containers publish no port |
| Network and mocks | `$(rv_n rs-net)`, with `$(rv_n rs-sonarr3)` (alias `rs-sonarr3`) and `$(rv_n rs-sonarr4)` (alias `rs-sonarr4`); no mock |
| Volumes and fixtures | `$(rv_n rs)`, new, for Houndarr. Each Sonarr image declares `VOLUME /config`, so its anonymous volume goes with `docker rm -f -v` at cleanup. The keys live in `$RV_TMP/rs-*.key` at mode 600 and go with `tmp/` |
| Locks | none |
| Time | about 18 minutes once the images are local: start and cycles 3, the refused hostname 3, the outage 3, the key 3, the show 4, reading 2 |
| Stop conditions | the Houndarr container exits, restarts or never logs `Application startup complete`; a Sonarr API key in Houndarr's log, its rows or a page (a credential leak) |
| Bullet rows | what the Sonarr client sends on wanted-list reads (sort key and direction, `includeSeries`) and how a real build answers; Sonarr wire models and older builds that leave fields out; the texts of a refused hostname, a rejected key and a real outage; the connection test; what the three passes search in a real library |

Code blocks leave out this prefix, which every Bash call needs (the names it sets are used throughout):

```bash
. ~/houndarr-verify/<run>/bin/rv.sh real-sonarr || exit 1; c="$(rv_n rs)"; base="$(rv_url 17)"; jar="$(rv_jar rs)"; s3="$(rv_n rs-sonarr3)"; s4="$(rv_n rs-sonarr4)"; . "$RV_BIN/form.sh" "$c" "$base" "$jar"; . "$RV_BIN/real-sonarr.sh";
```

`real-sonarr.sh` holds the `rs_*` functions; its header says what each does. Real Sonarr containers with no indexer and no download client can't download anything, and they answer a wrong key, a refused hostname and a sort request the way a real install does. Never print a key: it goes from `config.xml` into a 600-mode file, reaches Houndarr through `field@FILE`, and is counted with `grep -cF -f`. Houndarr runs at the default log level, since `rv_logs` refuses to save a debug-level log.

## 1. Images and the user's yes

Pick 3.0.10.1567, the build whose cutoff list answers 500 without a sort key and whose episode list leaves out the file and the series, and the Sonarr 4 that `reference/compatibility.md` names: `lscr.io/linuxserver/sonarr:3.0.10.1567-ls218` and, while the page says 4.0.20.3014, `lscr.io/linuxserver/sonarr:4.0.20.3014-ls6`.

```bash
docker image inspect -f '{{.Id}}' <sonarr3-image> <sonarr4-image>
```

When the setup's questions did not cover them, return NEEDS_USER with both image references, whether each is local, and the reason (no other scenario runs a real Sonarr). Start nothing before the yes, and pull nothing that is not local without it.

## 2. Start Sonarr and read its keys

```bash
net="$(rv_n rs-net)"; rv_net "$net" || exit 1
rv_run "$s3" --network "$net" --network-alias rs-sonarr3 -e TZ=UTC <sonarr3-image> > /dev/null || exit 1
rv_run "$s4" --network "$net" --network-alias rs-sonarr4 -e TZ=UTC <sonarr4-image> > /dev/null || exit 1
rs_up "$s3" && rs_up "$s4"
rv_rec real-sonarr-2-page rs_page "$s4"
for s in "$s3" "$s4"; do echo "$s without a key: $(docker exec "$s" curl -s -o /dev/null -w '%{http_code}' http://localhost:8989/api/v3/system/status)"; done
rs_key "$s3" "$RV_TMP/rs-3.key"; rs_key "$s4" "$RV_TMP/rs-4.key"
```

Expect: both up with the version the image names, PASS for the compatibility page's row, 401 without a key, and keys of 32 bytes. On a FAIL with an older image, ask for the page's version; with a newer one the page is behind, which is a finding about it.

## 3. Houndarr and five instances

```bash
rv_vol "$c" || exit 1
rv_run "$c" --network "$(rv_n rs-net)" -p "$(rv_port 17):8877" -e TZ=UTC -v "$c:/data" "$RV_IMAGE" > /dev/null || exit 1
rv_wait "$c" 'Application startup complete' 120 || exit 1
echo "setup $(rv_setup "$base") login $(rv_login "$base" "$jar")"
o=search_order=chronological
for n in 3 4; do
  rv_form_add "Real$n" sonarr "http://rs-sonarr$n:8989" "api_key@$RV_TMP/rs-$n.key" "$o"
  rv_form_add "Real$n Up" sonarr "http://rs-sonarr$n:8989" "api_key@$RV_TMP/rs-$n.key" "$o" missing_enabled=off cutoff_enabled=off
done
rv_form_add 'Real4 Cut' sonarr http://rs-sonarr4:8989 "api_key@$RV_TMP/rs-4.key" "$o" missing_enabled=off upgrade_enabled=off
```

Every pass is on unless told otherwise and Sleep is 1. Each add tests the connection on the server before it saves.

Expect: 200 five times, each with the new row; a 422 carries the connection test's reason in `$RV_BODY`.

## 4. Cycles against both builds

```bash
rs_till 150 rs_cycles 2 Real3 Real4 'Real3 Up' 'Real4 Up' 'Real4 Cut'
s4counts() {
  local n; rv_exit "$c"; rs_rows 0
  echo "sort warnings $(rv_count "$c" 'came back sorted by'), answers of 500 $(docker logs "$c" 2>&1 | grep -F 'HTTP Request:' | grep -cF 'HTTP/1.1 500')"
  for n in 3 4; do echo "cutoff lists read from Sonarr $n: $(docker logs "$c" 2>&1 | grep -F "rs-sonarr$n:8989/api/v3/wanted/cutoff" | grep -cF '200 OK')"; done
  docker logs "$c" 2>&1 | grep -oE '/wanted/(missing|cutoff)\?[^ "]*' | sed -E 's/page=[0-9]+&pageSize=[0-9]+&//' | sort | uniq -c
}
rv_rec real-sonarr-4-counts s4counts
```

Expect: `running 0 restarts=0`; no error row (an `info` row that there is nothing to upgrade is right for an empty library); 0 warnings and 0 answers of 500, beside at least one cutoff list read from each build; every wanted-list request with Sonarr's `_WANTED_SORT_KEY` (`clients/sonarr.py`) and `ascending`.

```bash
rv_rec real-sonarr-probe-3 bash "$RV_BIN/sonarr-probe.sh" "$s3"
rv_rec real-sonarr-probe-4 bash "$RV_BIN/sonarr-probe.sh" "$s4"
```

Expect: `sonarr-probe: PASS` twice, and the control on 3.0.10.1567: its unsorted cutoff list answers 500, so the sort is what keeps step 4 clean.

## 5. A refused hostname, on Sonarr 4

Sonarr 4 has an Allowed Hosts setting; Sonarr 3 has none, so its instances are the control.

```bash
rv_rec real-sonarr-5-before rs_ask sonarr http://rs-sonarr4:8989 "$RV_TMP/rs-4.key"
rs_max > "$RV_TMP/rs-5-max"
rv_rec real-sonarr-5-set rs_allow "$s4" rv.example
rv_rec real-sonarr-5-refused rs_ask sonarr http://rs-sonarr4:8989 "$RV_TMP/rs-4.key"
rs_till 90 rs_seen 3 "$(cat "$RV_TMP/rs-5-max")" '%HTTP 400%'
rv_rec real-sonarr-5-rows rs_rows "$(cat "$RV_TMP/rs-5-max")"
```

Expect: before, `Connected to Sonarr v` and the image's version; after, 422 with `Connection failed: HTTP 400. Sonarr refused the hostname "rs-sonarr4".` and the advice to add it to Allowed Hosts. One text per instance, with `line_break` and `address` 0:

- Real4 `missing list fetch failed: HTTP 400 from /api/v3/wanted/missing`;
- Real4 Cut `cutoff list fetch failed: HTTP 400 from /api/v3/wanted/cutoff`;
- Real4 Up `upgrade pool fetch failed: HTTP 400 from /api/v3/series`;
- none for Real3 and Real3 Up. A cycle that met the restart may add one `Could not reach` row and its closing one.

Then follow the message's own advice:

```bash
rs_max > "$RV_TMP/rs-5-max"
rv_rec real-sonarr-5-fix rs_allow "$s4" rv.example,rs-sonarr4
rv_rec real-sonarr-5-fixed rs_ask sonarr http://rs-sonarr4:8989 "$RV_TMP/rs-4.key"
rv_rec real-sonarr-5-type rs_ask lidarr http://rs-sonarr4:8989 "$RV_TMP/rs-4.key"
rs_till 90 rs_seen 3 "$(cat "$RV_TMP/rs-5-max")" '%is healthy again'
rv_rec real-sonarr-5-healed rs_rows "$(cat "$RV_TMP/rs-5-max")"
```

Expect: `Connected to Sonarr v` again; as Lidarr, `HTTP 404. Check the URL, and that the type matches the app.`; and one `is healthy again` row per Real4 instance.

## 6. A real outage, on Sonarr 4

```bash
rs_max > "$RV_TMP/rs-6-max"; docker stop -t 30 "$s4" > /dev/null; rv_now > "$RV_TMP/rs-6-stopped"
rs_till 100 rs_seen 3 "$(cat "$RV_TMP/rs-6-max")" 'Could not reach%'
end=$(($(date -u +%s) + 40)); while [ "$(date -u +%s)" -lt "$end" ]; do sleep 5; done
```

```bash
end=$(($(date -u +%s) + 30)); while [ "$(date -u +%s)" -lt "$end" ]; do sleep 5; done
rv_start "$s4"; rs_up "$s4"
rs_till 60 rs_seen 3 "$(cat "$RV_TMP/rs-6-max")" '%reachable again%'
rv_rec real-sonarr-6-rows rs_rows "$(cat "$RV_TMP/rs-6-max")"
echo "retries $(docker logs --since "$(cat "$RV_TMP/rs-6-stopped")" "$c" 2>&1 | grep -cF 'Supervisor: could not reach'), houndarr $(rv_exit "$c")"
```

The 70 s between the two calls keep Sonarr down across two more 30 s retries.

Expect, from `_run_search_cycle` and `_close_outage` in `engine/supervisor.py`: one `"Could not reach "` row and one `"is reachable again"` row per Real4 instance (`n` 1), beside at least 6 retries in the log, the control that the outage went on; no row for Real3 and Real3 Up.

## 7. A rejected key, on Sonarr 3

Give Sonarr 3 a new key, as regenerating it in its settings does, while Houndarr keeps the old one:

```bash
rs_max > "$RV_TMP/rs-7-max"
rs_new_key "$s3"; rs_key "$s3" "$RV_TMP/rs-3b.key"
rv_rec real-sonarr-7-test rs_ask sonarr http://rs-sonarr3:8989 "$RV_TMP/rs-3.key"
rs_till 130 rs_seen 2 "$(cat "$RV_TMP/rs-7-max")" '%HTTP 401%' 2
rv_rec real-sonarr-7-rows rs_rows "$(cat "$RV_TMP/rs-7-max")"
```

```bash
rs_max > "$RV_TMP/rs-7-max"
for n in Real3 'Real3 Up'; do rv_form_upd "$(rs_id "$n")" "api_key@$RV_TMP/rs-3b.key"; done
rs_till 130 rs_seen 2 "$(cat "$RV_TMP/rs-7-max")" '%is healthy again'
rv_rec real-sonarr-7-healed rs_rows "$(cat "$RV_TMP/rs-7-max")"
echo "Traceback x$(rv_count "$c" Traceback), control x$(rv_count "$c" 'Application startup complete')"
```

Expect: the test answers 422, `HTTP 401. Check URL/API key and try again.`; then in every failing cycle Real3 `missing list fetch failed: HTTP 401 from /api/v3/wanted/missing` and Real3 Up `upgrade pool fetch failed: HTTP 401 from /api/v3/series` (`n` at least 2, `line_break` and `address` 0), and nothing for the Real4 instances. With the new key saved, one `is healthy again` row each; an error row before it is the cycle that was already under way. 0 Tracebacks.

A text an open issue describes is recorded KNOWN #<n>, and a text no issue describes is an observation, classified under the release bar in this run.

## 8. One real show

Real records and real searches: one show of five episodes, tagged `rv-skip`. Sonarr reads its details from its own public metadata service; with no answer there this step is NOT RUN, never a finding.

```bash
for i in $(rv_q "$c" "SELECT id FROM instances WHERE enabled = 1" | jq -r '.[].id'); do rv_form_toggle "$i"; done
has() { [ "$(rs_lists "$1" | head -1 | jq .episodes)" -ge 5 ] 2> /dev/null; }
for s in "$s3" "$s4"; do rs_show "$s"; rs_till 60 has "$s"; done
```

```bash
for s in "$s3" "$s4"; do rs_seed "$s"; rs_lists "$s"; done
```

Expect `integrity ok`, then on both builds 5 episodes, 3 with a file, missing 2, cutoff 2. With other totals stop here: the seed did not take.

```bash
o=search_order=chronological
for n in 3 4; do k="$RV_TMP/rs-$n.key"; [ "$n" = 4 ] || k="$RV_TMP/rs-3b.key"
  rv_form_add "Lib$n" sonarr "http://rs-sonarr$n:8989" "api_key@$k" "$o" cutoff_sonarr_search_mode=season_context sleep_interval_mins=60
  rv_form_add "Tag$n" sonarr "http://rs-sonarr$n:8989" "api_key@$k" "$o" missing_enabled=off cutoff_enabled=off tag_filter_exclude=rv-skip sleep_interval_mins=60
done
ended() { local n; for n in Lib3 Lib4 Tag3 Tag4; do [ "$(rv_count "$c" "[$n] cycle complete")" -ge "$1" ] || return 1; done; }
rs_till 90 ended 1
rs_found > "$RV_TMP/rs-8-first"; rv_rec real-sonarr-8-first rs_found
for s in "$s3" "$s4"; do echo "$s"; rs_commands "$s"; done | tee "$RV_ART/logs/real-sonarr-8-commands.txt"
for n in 3 4; do echo "file lists read from Sonarr $n x$(rv_count "$c" "rs-sonarr$n:8989/api/v3/episodefile")"; done
```

Expect, the same on both builds:

- 4 `searched` and no `error` for each Lib instance: missing on episodes 1 and 2, cutoff once on item `-1001` (series 1, season 1), upgrade on episode 5; 4 cooldowns of the same kinds;
- none for Tag3 and Tag4: the show carries the excluded tag;
- Sonarr itself holds three `EpisodeSearch` with those ids and one `SeasonSearch`, none `failed`;
- the file list read at least once from Sonarr 3 and never from Sonarr 4. Sonarr before 4.0.9.2421 leaves the file and the series out of its episode list, so there the files come from a list of their own and the tags from the series list. v1.14.0 searches 3 on Sonarr 3: its upgrade pass never finds anything there.

Then a refresh and a second cycle, with one cooldown that has to go:

```bash
for n in Lib3 Lib4; do
  i="$(rs_id "$n")"
  rv_x "$c" "INSERT INTO cooldowns (instance_id, item_id, item_type, search_kind, searched_at) VALUES ($i, 9999001, 'episode', 'cutoff', strftime('%Y-%m-%dT%H:%M:%f', 'now') || '000Z')" > /dev/null
  t="$(rv_now)"; echo "$n toggles $(rv_form_toggle "$i") $(rv_form_toggle "$i")"
  rv_wait "$c" "reconciled cooldowns for instance $i: removed 1 stale" 40 "$t"
done
two() { [ "$(rv_count "$c" '[Lib3] cycle complete')" -ge 2 ] && [ "$(rv_count "$c" '[Lib4] cycle complete')" -ge 2 ]; }
rs_till 60 two
rv_rec real-sonarr-8-second rs_found; rs_found | diff "$RV_TMP/rs-8-first" - && echo "same searches, same cooldowns"
for s in "$s3" "$s4"; do rs_lists "$s"; done
```

Expect: the planted cooldown removed on both, then `same searches, same cooldowns`: nothing is searched twice and the season's cooldown survives. Both builds still read missing 2 and cutoff 2; other totals mean that Sonarr's own disk scan dropped the seeded files, which makes this INCONCLUSIVE.

## 9. No key in Houndarr's surfaces

```bash
rv_rec real-sonarr-9-leak rs_leak "$RV_TMP/rs-3.key" "$RV_TMP/rs-3b.key" "$RV_TMP/rs-4.key"
echo "controls, config.xml: $(docker exec "$s3" cat /config/config.xml | grep -cF -f "$RV_TMP/rs-3b.key") $(docker exec "$s4" cat /config/config.xml | grep -cF -f "$RV_TMP/rs-4.key")"
```

Expect: every page 200 with `keys=0` and `names` above 0, `hidden=1` on each Edit form (the stored key's stand-in, so the form was read); log and rows 0 for all three keys. Controls 1 and 1: the files hold the keys Sonarr uses. Any other count on a Houndarr surface is a P0 stop.

## 10. The previous release (optional)

Only when the age of a behaviour decides a finding's class: stop Houndarr (`docker stop -t 30 "$c"`), run `RV_PREV_IMAGE` as `$(rv_n rs-prev)` on a new volume of that name, on offset 17 and the same network, set `c` and `jar` to it, source `form.sh` again, set up, log in and repeat the one step that decides it. Use a valid key for a wrong type, or it answers 401 again. Stop it afterwards.

## 11. Close

Stop Houndarr before the Sonarr containers, so no outage row lands on top of the recorded ones:

```bash
docker stop -t 30 "$c" > /dev/null; rv_exit "$c"; rv_logs "$c" real-sonarr
L="$RV_ART/logs/real-sonarr.log"; for k in 3 3b 4; do echo "key $k in the saved log x$(grep -cF -f "$RV_TMP/rs-$k.key" "$L")"; done
echo "control, starts x$(grep -cF 'Application startup complete' "$L"); unexpected shapes x$(grep -cF 'answer did not have the expected shape' "$L")"
docker stop -t 30 "$s3" "$s4" > /dev/null
```

Expect: exit 0, 0 keys, 1 start, 0 unexpected shapes. The last count can't show a field that a build leaves out, since the wire models allow that; step 8's searches can. Containers, their volumes and the network stay until cleanup.

## Evidence to save

`$RV_ART/evidence/real-sonarr.md` with one row per expectation, the approved image references and ids, the `real-sonarr-*.txt` files the steps write, and `real-sonarr.log`. Never a key, and never a Sonarr `config.xml`.

## Known limits

- One show with one season; no indexer or download client, so queue reads stay empty and no search ever finds anything.
- Two Sonarr builds. Whisparr v2 before 2.1.0.105 leaves the same fields out; only tests cover it. Other real apps are the integrations scenario's.
- The seeded files are rows in Sonarr's database, not files on disk.
- Over plain HTTP on a private network; TLS and a reverse proxy in front of Sonarr are not covered.
