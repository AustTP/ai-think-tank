# Dara blockout packet — verification evidence

Scope: six already-published artifacts under `library/series/pilot/characters/dara/`. The verifier row is out of scope: no Python file was imported, written, or run. No mesh or view was regenerated.

## Commands and observed exit statuses

Executed from `/workspace` under Bash with `LC_ALL=C`.

text
$ sed -nE s@\^\<tr\>\<th\ scope=\"row\"\>\<a\ href=\"\(\[\^\"\]+\)\"\>\\1\</a\>\</th\>\<td\>\(\[0-9\]+\)\</td\>\<td\>\<code\>\(\[0-9a-f\]\{64\}\)\</code\>\</td\>\</tr\>\$@\\1\ \\2\ \\3@p .library-artifacts/da392697524846e0/index.html
README.md 1504 2b1bee2f5210a792ab888185cb3c25a503e7dbc3c1f148864bc21b177599d5cc
dara-okafor.obj 5955 c0d13566ecbb08a7909ec14dcfeb22c8ada607f0ef62608968f48517221e3d79
verify_blockout.py 6302 e346fbb19057c1f15e9abf02fc918ab315363c30c7442c0604eed5edae48cdea
front.txt 3710 1bc5f4aa01a18c76965460a3346cc25893b6e0ff78d8ef37314e3e14fef1a9ec
three-quarter.txt 3718 ddd3d6b8b4e413909cdebc1260f9418245720517b5b1445e05675b8dd8f8850b
side.txt 3709 2f6635979b75ff65337f3a634fe7957e2ee5676e4a38724e62570e96c4f6e2aa
exit=0

$ sha256sum -- .library-artifacts/2b1bee2f5210a792/README.md
2b1bee2f5210a792ab888185cb3c25a503e7dbc3c1f148864bc21b177599d5cc  .library-artifacts/2b1bee2f5210a792/README.md
exit=0

$ wc -c -- .library-artifacts/2b1bee2f5210a792/README.md
1504 .library-artifacts/2b1bee2f5210a792/README.md
exit=0

$ awk -v name=README.md \$1\ ==\ name\ \{\ print\ \$2\,\ \$3\;\ n++\ \}\ END\ \{\ exit\ \(n\ \!=\ 1\)\ \}
1504 2b1bee2f5210a792ab888185cb3c25a503e7dbc3c1f148864bc21b177599d5cc
exit=0

$ test 2b1bee2f5210a792ab888185cb3c25a503e7dbc3c1f148864bc21b177599d5cc = 2b1bee2f5210a792ab888185cb3c25a503e7dbc3c1f148864bc21b177599d5cc
exit=0

$ test 1504 = 1504
exit=0

$ sha256sum -- .library-artifacts/c0d13566ecbb08a7/dara-okafor.obj
c0d13566ecbb08a7909ec14dcfeb22c8ada607f0ef62608968f48517221e3d79  .library-artifacts/c0d13566ecbb08a7/dara-okafor.obj
exit=0

$ wc -c -- .library-artifacts/c0d13566ecbb08a7/dara-okafor.obj
5955 .library-artifacts/c0d13566ecbb08a7/dara-okafor.obj
exit=0

$ awk -v name=dara-okafor.obj \$1\ ==\ name\ \{\ print\ \$2\,\ \$3\;\ n++\ \}\ END\ \{\ exit\ \(n\ \!=\ 1\)\ \}
5955 c0d13566ecbb08a7909ec14dcfeb22c8ada607f0ef62608968f48517221e3d79
exit=0

$ test c0d13566ecbb08a7909ec14dcfeb22c8ada607f0ef62608968f48517221e3d79 = c0d13566ecbb08a7909ec14dcfeb22c8ada607f0ef62608968f48517221e3d79
exit=0

$ test 5955 = 5955
exit=0

$ test c0d13566ecbb08a7909ec14dcfeb22c8ada607f0ef62608968f48517221e3d79 = c0d13566ecbb08a7909ec14dcfeb22c8ada607f0ef62608968f48517221e3d79
exit=0

$ sha256sum -- .library-artifacts/1bc5f4aa01a18c76/front.txt
1bc5f4aa01a18c76965460a3346cc25893b6e0ff78d8ef37314e3e14fef1a9ec  .library-artifacts/1bc5f4aa01a18c76/front.txt
exit=0

$ wc -c -- .library-artifacts/1bc5f4aa01a18c76/front.txt
3710 .library-artifacts/1bc5f4aa01a18c76/front.txt
exit=0

$ awk -v name=front.txt \$1\ ==\ name\ \{\ print\ \$2\,\ \$3\;\ n++\ \}\ END\ \{\ exit\ \(n\ \!=\ 1\)\ \}
3710 1bc5f4aa01a18c76965460a3346cc25893b6e0ff78d8ef37314e3e14fef1a9ec
exit=0

$ test 1bc5f4aa01a18c76965460a3346cc25893b6e0ff78d8ef37314e3e14fef1a9ec = 1bc5f4aa01a18c76965460a3346cc25893b6e0ff78d8ef37314e3e14fef1a9ec
exit=0

$ test 3710 = 3710
exit=0

$ grep -nFx -- Vertices:\ 160\ \|\ Faces:\ 120 .library-artifacts/1bc5f4aa01a18c76/front.txt
2:Vertices: 160 | Faces: 120
exit=0

$ sha256sum -- .library-artifacts/ddd3d6b8b4e41390/three-quarter.txt
ddd3d6b8b4e413909cdebc1260f9418245720517b5b1445e05675b8dd8f8850b  .library-artifacts/ddd3d6b8b4e41390/three-quarter.txt
exit=0

$ wc -c -- .library-artifacts/ddd3d6b8b4e41390/three-quarter.txt
3718 .library-artifacts/ddd3d6b8b4e41390/three-quarter.txt
exit=0

$ awk -v name=three-quarter.txt \$1\ ==\ name\ \{\ print\ \$2\,\ \$3\;\ n++\ \}\ END\ \{\ exit\ \(n\ \!=\ 1\)\ \}
3718 ddd3d6b8b4e413909cdebc1260f9418245720517b5b1445e05675b8dd8f8850b
exit=0

$ test ddd3d6b8b4e413909cdebc1260f9418245720517b5b1445e05675b8dd8f8850b = ddd3d6b8b4e413909cdebc1260f9418245720517b5b1445e05675b8dd8f8850b
exit=0

$ test 3718 = 3718
exit=0

$ grep -nFx -- Vertices:\ 160\ \|\ Faces:\ 120 .library-artifacts/ddd3d6b8b4e41390/three-quarter.txt
2:Vertices: 160 | Faces: 120
exit=0

$ sha256sum -- .library-artifacts/2f6635979b75ff65/side.txt
2f6635979b75ff65337f3a634fe7957e2ee5676e4a38724e62570e96c4f6e2aa  .library-artifacts/2f6635979b75ff65/side.txt
exit=0

$ wc -c -- .library-artifacts/2f6635979b75ff65/side.txt
3709 .library-artifacts/2f6635979b75ff65/side.txt
exit=0

$ awk -v name=side.txt \$1\ ==\ name\ \{\ print\ \$2\,\ \$3\;\ n++\ \}\ END\ \{\ exit\ \(n\ \!=\ 1\)\ \}
3709 2f6635979b75ff65337f3a634fe7957e2ee5676e4a38724e62570e96c4f6e2aa
exit=0

$ test 2f6635979b75ff65337f3a634fe7957e2ee5676e4a38724e62570e96c4f6e2aa = 2f6635979b75ff65337f3a634fe7957e2ee5676e4a38724e62570e96c4f6e2aa
exit=0

$ test 3709 = 3709
exit=0

$ grep -nFx -- Vertices:\ 160\ \|\ Faces:\ 120 .library-artifacts/2f6635979b75ff65/side.txt
2:Vertices: 160 | Faces: 120
exit=0

$ sha256sum -- .library-artifacts/da392697524846e0/index.html
da392697524846e0b00f7be1124a487d15b6c26c6702ac84b00a1b1456225353  .library-artifacts/da392697524846e0/index.html
exit=0

$ wc -c -- .library-artifacts/da392697524846e0/index.html
1444 .library-artifacts/da392697524846e0/index.html
exit=0

$ awk -v name=index.html \$1\ ==\ name\ \{\ found\ =\ 1\ \}\ END\ \{\ exit\ found\ \}
exit=0

$ grep -Fx -- This\ manifest\ omits\ its\ own\ size\ and\ digest.\</p\> .library-artifacts/da392697524846e0/index.html
This manifest omits its own size and digest.</p>
exit=0

$ test da392697524846e0b00f7be1124a487d15b6c26c6702ac84b00a1b1456225353 = da392697524846e0b00f7be1124a487d15b6c26c6702ac84b00a1b1456225353
exit=0

$ test 1444 = 1444
exit=0



The `awk` lookups in this transcript receive the parsed `sed` output on stdin.

## File checks

| File | Bytes (actual / expected) | Actual SHA-256 | Expected SHA-256 | Reference | Result |
| --- | ---: | --- | --- | --- | --- |
| `README.md` | 1504 / 1504 | `2b1bee2f5210a792ab888185cb3c25a503e7dbc3c1f148864bc21b177599d5cc` | `2b1bee2f5210a792ab888185cb3c25a503e7dbc3c1f148864bc21b177599d5cc` | Imported index.html | MATCH |
| `dara-okafor.obj` | 5955 / 5955 | `c0d13566ecbb08a7909ec14dcfeb22c8ada607f0ef62608968f48517221e3d79` | `c0d13566ecbb08a7909ec14dcfeb22c8ada607f0ef62608968f48517221e3d79` | Imported index.html | MATCH |
| `front.txt` | 3710 / 3710 | `1bc5f4aa01a18c76965460a3346cc25893b6e0ff78d8ef37314e3e14fef1a9ec` | `1bc5f4aa01a18c76965460a3346cc25893b6e0ff78d8ef37314e3e14fef1a9ec` | Imported index.html | MATCH |
| `three-quarter.txt` | 3718 / 3718 | `ddd3d6b8b4e413909cdebc1260f9418245720517b5b1445e05675b8dd8f8850b` | `ddd3d6b8b4e413909cdebc1260f9418245720517b5b1445e05675b8dd8f8850b` | Imported index.html | MATCH |
| `side.txt` | 3709 / 3709 | `2f6635979b75ff65337f3a634fe7957e2ee5676e4a38724e62570e96c4f6e2aa` | `2f6635979b75ff65337f3a634fe7957e2ee5676e4a38724e62570e96c4f6e2aa` | Imported index.html | MATCH |
| `index.html` | 1444 / 1444 | `da392697524846e0b00f7be1124a487d15b6c26c6702ac84b00a1b1456225353` | `da392697524846e0b00f7be1124a487d15b6c26c6702ac84b00a1b1456225353` | Library copy receipt; no manifest self-row | MATCH (receipt only) |

## View counts

Expected exact header: `Vertices: 160 | Faces: 120`.

- `front.txt`: MATCH (exact full line, grep exit 0).
- `three-quarter.txt`: MATCH (exact full line, grep exit 0).
- `side.txt`: MATCH (exact full line, grep exit 0).

**Result: PASS.** All five in-scope manifest rows match, including the full `c0d13566…` OBJ digest. The manifest itself matches the Library copy receipt only. All three view headers match.

2026-12-04 close-out: pass-1 index.html embeds the verification record; digests re-checked in workspace, all MATCH.
