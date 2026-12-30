"""Offline retrieval evaluation. Labels are document number + literal evidence anchor."""
import statistics
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.database import connect_db, init_db
from app.services.documents import ingest_document
from app.services.grounding import weak_evidence
from app.services.retrieval import RetrievedChunk, build_safe_fts_query, retrieve_chunks

# Two independent facts per bulletin. Every anchor must occur in an indexed chunk.
BULLETINS = [
    ("Juniper", "The Juniper ferry departs from pier 47 on Monday mornings with compressed cargo.", "Passengers must present an amber boarding pass before entering the Juniper terminal."),
    ("Juniper East", "Juniper East trains depart platform 17 every Friday evening after inspection.", "East station permits folding bicycles only in the final carriage during peak hours."),
    ("Tidal lab", "The salinity probe requires calibration every 18 days using sterile water samples.", "Store the spare electrode in potassium chloride solution inside the locked cabinet."),
    ("Network", "The internal telemetry gateway uses MQTT over TLS on port 8883 for all sensors.", "Rotate client certificates every ninety days and revoke lost keys immediately."),
    ("Backups", "Archive snapshots are compressed using zstd and retained for forty days on site.", "Restore drills run each Thursday under supervision of the database administrator."),
    ("Orchid", "Orchid greenhouse irrigation begins at sunrise and runs for twelve minutes daily.", "During winter the greenhouse vents close when the temperature falls below 9 degrees."),
    ("Café", "The Café Lumière kitchen stocks cardamom pastries in the refrigerated display.", "The pâtisserie accepts contactless payments only during the evening service."),
    ("North trail", "The northern trail crosses a suspension bridge near the granite outcrop above town.", "Hikers collect overnight permits from the ranger office at Willow Lake before noon."),
    ("Atlas archive", "The old Atlas handbook assigns all Atlas freight deliveries to warehouse Indigo.", "The old handbook lists Vera as the Atlas freight coordinator until the end of May."),
    ("Atlas update", "A June correction moves Atlas freight deliveries to warehouse Copper from today.", "The revised roster names Paolo as the new logistics coordinator for all depots."),
    ("Wind farm", "Turbine blades undergo ultrasonic testing after each major storm on the coast.", "Maintenance crews wear insulated gloves when inspecting the control enclosure."),
    ("Library", "The reading room closes at midnight on weekdays except during public holidays.", "Borrowers can renew reference manuals twice through the self service kiosk."),
    ("Orion", "Orion microscope images are stored as lossless TIFF files on the laboratory server.", "Use immersion oil with the highest magnification objective to avoid distortion."),
    ("Orionis", "Orionis telescope images require a red filter for observing the autumn nebula.", "The observatory restricts visitor access to groups of six after sunset."),
    ("Bakery", "Sourdough loaves ferment overnight in covered baskets before baking on stone.", "The baker checks the internal temperature of every loaf with a digital thermometer."),
    ("Clinic", "The vaccine refrigerator triggers an audible alarm above eight degrees Celsius.", "A backup generator supplies emergency power to the pharmacy for seventy hours."),
    ("Transit", "The airport shuttle stops at the museum entrance before reaching the terminal.", "Children under eleven travel without a ticket when accompanied by a paying adult."),
    ("Field notes", "The naïveté of the initial hypothesis led to an unexpected chemical reaction.", "Researchers recorded Δέλτα as the name of the fourth sampling site near the estuary."),
]
LONG = ("After reviewing extensive background material including previous information records reports "
        "notes references sections observations examples context additional details general summary "
        "explanations current discussion related topics supporting documentation please identify ")
CASES = [
    ("exact", "When does the Juniper ferry depart?", "1:Monday"),
    ("exact", "Where are amber boarding passes needed?", "1:amber"),
    ("exact", "What does the spare electrode sit in?", "3:potassium chloride"),
    ("exact", "Who supervises restore drills?", "5:database administrator"),
    ("exact", "Where is the suspension bridge?", "8:granite"),
    ("exact", "When are turbine blades inspected?", "11:storm"),
    ("exact", "When does the reading room close?", "12:midnight"),
    ("exact", "How does sourdough ferment?", "15:baskets"),
    ("numeric", "Which pier is used by Juniper?", "1:47"),
    ("numeric", "What is the salinity probe calibration interval?", "3:18"),
    ("numeric", "How long does irrigation run?", "6:twelve"),
    ("numeric", "At what temperature do vents close?", "6:9 degrees"),
    ("numeric", "How many visitors at the observatory?", "14:six"),
    ("numeric", "How long can emergency power last?", "16:seventy"),
    ("technical", "Which MQTT TLS port?", "4:8883"),
    ("technical", "How often to rotate client certificates?", "4:ninety"),
    ("technical", "Which codec compresses archive snapshots?", "5:zstd"),
    ("technical", "What file format stores lossless microscope images?", "13:TIFF"),
    ("technical", "Why use immersion oil?", "13:distortion"),
    ("technical", "What triggers the refrigerator alarm?", "16:eight"),
    ("similar", "Which platform for Juniper East?", "2:17"),
    ("similar", "Where can East station bicycles go?", "2:final carriage"),
    ("similar", "What filter is used for Orionis images?", "14:red filter"),
    ("similar", "Where are Orion images kept?", "13:laboratory server"),
    ("multi", "Compare the Juniper ferry and East trains schedules", "1:Monday|2:Friday"),
    ("multi", "Compare generator duration and archive retention", "16:seventy|5:forty"),
    ("multi", "What temperature limits apply to vents and vaccine storage?", "6:9 degrees|16:eight"),
    ("conflict", "Which warehouse receives Atlas freight deliveries?", "9:Indigo|10:Copper"),
    ("conflict", "Who is listed as coordinator in the handbook and revised roster?", "9:Vera|10:Paolo"),
    ("duplicate", "Where did Atlas freight move in June?", "10:Copper"),
    ("duplicate", "Which warehouse did the old Atlas handbook specify?", "9:Indigo"),
    ("paraphrase", "Where can a hiker get a permit?", "8:ranger office"),
    ("paraphrase", "What keeps the pharmacy running during a blackout?", "16:generator"),
    ("paraphrase", "What protective clothing do crews need?", "11:gloves"),
    ("paraphrase", "Which youngsters ride for free?", "17:eleven"),
    ("paraphrase", "Where can I extend my manual loan?", "12:kiosk"),
    ("paraphrase", "What instrument measures bread heat?", "15:thermometer"),
    ("paraphrase", "When are certificate rotations due?", "4:ninety"),
    ("paraphrase", "Where do the shuttles stop?", "17:museum"),
    ("paraphrase", "How should I inspect a turbine blade?", "11:ultrasonic"),
    ("long", LONG + "the boarding pass colour", "1:amber"),
    ("long", LONG + "the departure day for East trains", "2:Friday"),
    ("long", LONG + "which filter is needed for the nebula", "14:red filter"),
    ("long", LONG + "the schedule for greenhouse irrigation", "6:sunrise"),
    ("unicode", "What does Café Lumière sell?", "7:cardamom"),
    ("unicode", "What does the pâtisserie accept?", "7:contactless"),
    ("unicode", "What did naïveté cause?", "18:reaction"),
    ("unicode", "Where was Δέλτα?", "18:estuary"),
    ("assumption", "Does Juniper sail from pier 99?", "1:47"),
    ("assumption", "Are renewals of reference manuals unlimited?", "12:twice"),
    ("assumption", "Do all children require a ticket?", "17:eleven"),
    ("assumption", "Is the MQTT port 80?", "4:8883"),
]
NEGATIVES = ["Who won the marathon?", "How much is a ferry ticket?", "When is the next eclipse?",
             "What is the airport runway length?", "Where is the dental clinic?", "List all volcanoes",
             "What is the mayor's name?", "Why do penguins migrate?", "How much water is in the ocean?",
             "What does the company pay for electricity?"]


def seed(db):
    for title, a, b in BULLETINS:
        ingest_document(db, filename=title + ".txt", raw_bytes=(a + "\n\n" + b).encode(),
                        chunk_size=128, chunk_overlap=16)
    # Simulate three legacy byte-identical copies without bypassing application checks in production.
    for _ in range(3):
        doc = db.execute("""INSERT INTO documents(
                title,original_name,file_ext,byte_size,sha256,content,chunk_count,created_at,folder_id
            )
            SELECT title,original_name,file_ext,byte_size,sha256,content,chunk_count,created_at,folder_id
            FROM documents WHERE id=9""").lastrowid
        for row in db.execute("SELECT * FROM document_chunks WHERE document_id=9").fetchall():
            cid = db.execute("""INSERT INTO document_chunks(document_id,chunk_index,start_char,end_char,content)
                VALUES (?,?,?,?,?)""", (doc, row["chunk_index"], row["start_char"], row["end_char"], row["content"])).lastrowid
            db.execute("INSERT INTO chunks_fts(rowid,content) VALUES(?,?)", (cid, row["content"]))


def evaluate(db, retrieve=retrieve_chunks):
    times, scores, flagged = [], {}, 0
    def search(query):
        start = time.perf_counter()
        hits = retrieve(db, query)
        times.append((time.perf_counter() - start)*1000)
        return hits

    for category, query, labels in CASES:
        hits = search(query)
        flagged += weak_evidence(query, hits)
        for level in ("document", "evidence"):
            ranks = []
            for label in labels.split("|"):
                doc, anchor = label.split(":")
                assert db.execute("SELECT 1 FROM document_chunks WHERE document_id=? AND instr(content,?)",
                                  (doc, anchor)).fetchone(), label
                ranks.append(next((i for i, hit in enumerate(hits, 1)
                                   if (9 if hit.document_id > len(BULLETINS) else hit.document_id) == int(doc)
                                   and (level == "document" or anchor in hit.excerpt)), 99))
            row = [sum(r <= k for r in ranks)/len(ranks) for k in (1, 3, 4)]
            row.append(1/min(ranks) if min(ranks) <= 4 else 0)
            scores.setdefault(level, []).append(row)
            if level == "evidence":
                scores.setdefault(category, []).append(row)
    negatives = [(q, search(q)) for q in NEGATIVES]
    irrelevant = sum(bool(hits) for q, hits in negatives)
    print("Advisories on answerable questions", flagged, "on negative hits",
          sum(weak_evidence(q, hits) for q, hits in negatives))
    for label, rows in scores.items():
        print(label, len(rows), *(round(statistics.mean(col), 4) for col in zip(*rows)))
    print("negative hits", irrelevant, "/", len(NEGATIVES), "mean ms", round(statistics.mean(times), 3),
          "p95 ms", round(sorted(times)[int(len(times)*.95)], 3))
    return scores


def compare_indexes(db):
    """Test alternate FTS layouts only on the throwaway evaluation database."""
    for tokenizer, title_weight in (("porter unicode61", 0), ("unicode61", 2)):
        db.execute("DROP TABLE IF EXISTS temp.candidate")
        db.execute(f"CREATE VIRTUAL TABLE temp.candidate USING fts5(body,title,tokenize='{tokenizer}')")
        db.execute("""INSERT INTO candidate(rowid,body,title)
                      SELECT c.id,c.content,CASE WHEN ? THEN d.title ELSE '' END
                      FROM document_chunks c JOIN documents d ON d.id=c.document_id""", (title_weight,))

        def trial(conn, query):
            found = []
            seen = set()
            for row in conn.execute("""
                SELECT c.*, d.title, bm25(candidate,1,?) AS score FROM candidate
                JOIN document_chunks c ON c.id=candidate.rowid
                JOIN documents d ON d.id=c.document_id WHERE candidate MATCH ?
                ORDER BY score,c.document_id,c.chunk_index""", (title_weight, build_safe_fts_query(query))):
                if row["content"] in seen:
                    continue
                seen.add(row["content"])
                found.append(RetrievedChunk(f"S{len(found)+1}", row["document_id"], row["title"],
                                            row["id"], row["chunk_index"], row["content"], row["score"]))
                if len(found) == 4:
                    break
            return found
        print(tokenizer, "title weight", title_weight)
        evaluate(db, trial)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder)/"evaluation.sqlite3"
        init_db(path)
        conn = connect_db(path)
        seed(conn)
        print("level n Recall@1 Recall@3 Recall@4 MRR@4")
        evaluate(conn)
        if "--compare" in sys.argv:
            compare_indexes(conn)
        conn.close()
