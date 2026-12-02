# CHANGELOG



## v0.192.0 (2026-12-02)

### Feature

* feat: file drop anywhere with a store dialog, per-UI Simulation tab layout (asTab.group), SIN Model tab; fix viewer keys on the three.js-free viewport, GLB welds/mass points, Genie set refs (#637)

Co-authored-by: adapy-bundle-bot &lt;adapy-bundle-bot@users.noreply.github.com&gt; ([`ad88b32`](https://github.com/Krande/adapy/commit/ad88b32cf213be1cfa4deb1c1a8fd3c3291ba5d8))


## v0.191.0 (2026-12-02)

### Feature

* feat(e3d): strict macro writing, catalogue needs and a placement plan (#634) ([`523aced`](https://github.com/Krande/adapy/commit/523aced5d1669ee2eced7d7aaf722cfc0923d3e8))


## v0.190.1 (2026-12-02)

### Fix

* fix(cad): one source loader for worker and browser; Pyodide STEP reads use adacpp&#39;s C++ parser; strict STEP reads never drop solids (#633) ([`f7b3abe`](https://github.com/Krande/adapy/commit/f7b3abe12e364e74fe34e8abf81452f9e1e8d442))


## v0.190.0 (2026-12-02)

### Feature

* feat: bulk keep-provider for duplicates across providers (#631)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt;
Co-authored-by: adapy-bundle-bot &lt;adapy-bundle-bot@users.noreply.github.com&gt; ([`0d4bfeb`](https://github.com/Krande/adapy/commit/0d4bfeb2cca38f6be590991a2daa61a7f1214acc))


## v0.189.1 (2026-12-02)

### Fix

* fix(sat): read GeniE binary (SAB) bodies with curved faces (#632) ([`8312150`](https://github.com/Krande/adapy/commit/831215078b29b8672692cff604018dcae12f464c))


## v0.189.0 (2026-12-02)

### Feature

* feat(viewer): mirror, settings profiles, panel reveal, colour by design properties, and builder fixes (#617)

Co-authored-by: Claude Opus 5.5 (1M context) &lt;noreply@anthropic.com&gt; ([`56c1aec`](https://github.com/Krande/adapy/commit/56c1aec614409c64e8bc2955ce10c9628791e5ab))


## v0.188.0 (2026-12-01)

### Feature

* feat: attribute value suggestions load a page at a time, with server-side prefix search (#630)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt;
Co-authored-by: adapy-bundle-bot &lt;adapy-bundle-bot@users.noreply.github.com&gt; ([`c4a3b48`](https://github.com/Krande/adapy/commit/c4a3b4826b5a025a920d56557b82dbb22a29556a))


## v0.187.1 (2026-12-01)

### Fix

* fix: the Pyodide job watchdog tells a slow install from a stuck one (#629)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt;
Co-authored-by: adapy-bundle-bot &lt;adapy-bundle-bot@users.noreply.github.com&gt; ([`fc1d926`](https://github.com/Krande/adapy/commit/fc1d92646f749e13246675ff39ba7928b3b1e474))


## v0.187.0 (2026-12-01)

### Feature

* feat: database purge and cross-provider precedence, Kill for browser jobs, face highlight and hidden derived namespaces (#628)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt;
Co-authored-by: adapy-bundle-bot &lt;adapy-bundle-bot@users.noreply.github.com&gt; ([`02059e9`](https://github.com/Krande/adapy/commit/02059e92a32ffeedaaec6657ad56f42214786974))


## v0.186.0 (2026-12-01)

### Feature

* feat: ada-cpp 0.50.1, native SIN record indexes, large result files that open in the browser without downloading them whole, composed-shell chrome keys fixed, and one scene frame for both viewports (#626)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt;
Co-authored-by: adapy-bundle-bot &lt;adapy-bundle-bot@users.noreply.github.com&gt; ([`99135a9`](https://github.com/Krande/adapy/commit/99135a938e52f6f1fc3d5563d70b0c89cc40c58e))


## v0.185.0 (2026-11-30)

### Feature

* feat: faster Pyodide cold start: trimesh off the import ada path, install progress counted by the job watchdog (#625)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt;
Co-authored-by: adapy-bundle-bot &lt;adapy-bundle-bot@users.noreply.github.com&gt; ([`f5a2968`](https://github.com/Krande/adapy/commit/f5a2968c6bae60541cb8f5d449c6f2d526d8ee35))


## v0.184.2 (2026-11-30)

### Fix

* fix(viewer): refetch worker-advertised catalogs when the advertisements move (#624)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt;
Co-authored-by: adapy-bundle-bot &lt;adapy-bundle-bot@users.noreply.github.com&gt; ([`6433443`](https://github.com/Krande/adapy/commit/6433443955f277089a9a11fe2f1102a1b3eba544))


## v0.184.1 (2026-11-30)

### Fix

* fix(meshing): partition plates in one OCC fragment; gmsh no longer meshes superseded surfaces (#623)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`9d54703`](https://github.com/Krande/adapy/commit/9d54703c14904d60c95be34f21c1f42b88f769c1))


## v0.184.0 (2026-11-30)

### Feature

* feat(fea): the browser&#39;s SIN base bake opens from a record index it is given, and ships it (#621)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`f1e9c1d`](https://github.com/Krande/adapy/commit/f1e9c1d1893d1bc2378b3ebbae215fb547de9c44))


## v0.183.0 (2026-11-30)

### Feature

* feat(fea): download a SIN into its OPFS copy before the browser base bake opens it (#620)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt;
Co-authored-by: adapy-bundle-bot &lt;adapy-bundle-bot@users.noreply.github.com&gt; ([`d8781f1`](https://github.com/Krande/adapy/commit/d8781f1d8d8c5c7e7720cd1ba7162682e38fe82d))


## v0.182.1 (2026-11-30)

### Fix

* fix(fea): solid beams from a later manifest, unloaded results stay unloaded, SIN bake progress follows its reading (#619)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt;
Co-authored-by: adapy-bundle-bot &lt;adapy-bundle-bot@users.noreply.github.com&gt; ([`9050a15`](https://github.com/Krande/adapy/commit/9050a157f2f5fec0eae88a664e428b8eb73d75ee))


## v0.182.0 (2026-11-29)

### Feature

* feat(fea): lazy browser SIN bake — mesh and first step first, other steps on request (#616)

Co-authored-by: adapy-bundle-bot &lt;adapy-bundle-bot@users.noreply.github.com&gt;
Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`8897a86`](https://github.com/Krande/adapy/commit/8897a86256724b1d772022935e9b2addf28d5932))


## v0.181.0 (2026-11-28)

### Feature

* feat(export): one glTF/GLB export path, native NGEOM writer first (#615)

Co-authored-by: adapy-bundle-bot &lt;adapy-bundle-bot@users.noreply.github.com&gt;
Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`55aa739`](https://github.com/Krande/adapy/commit/55aa739b09f52f46d0b0e6523c4a404ed348cc06))


## v0.180.0 (2026-11-28)

### Feature

* feat(ifc): native IFC backend: members, no ifcopenshell at runtime, parity corpus (#614)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`737f651`](https://github.com/Krande/adapy/commit/737f65176d90f6413aa82b6d62c74922b28b9af3))


## v0.179.0 (2026-11-28)

### Feature

* feat: browser-first compute, admin execution policy, opt-in worker access (#609)

Co-authored-by: adapy-bundle-bot &lt;adapy-bundle-bot@users.noreply.github.com&gt;
Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`3b0588d`](https://github.com/Krande/adapy/commit/3b0588d1a287da738825f7d4a87be0dbdc4f4a90))


## v0.178.2 (2026-11-27)

### Fix

* fix(ifc): native IFC reader keeps product names; native member scan keeps beam orientation (#613) ([`aabb19e`](https://github.com/Krande/adapy/commit/aabb19eafe47a8990983267620a32b0f260934bc))


## v0.178.1 (2026-11-27)

### Fix

* fix(ifc): read a half-space-cut beam and a rounded hollow POLY section back as they were written (#612) ([`d5458e2`](https://github.com/Krande/adapy/commit/d5458e2847c73311844ea7a61143f4fd5dffeb50))


## v0.178.0 (2026-11-27)

### Feature

* feat(sweeps): full export of only the collections missing one (#611)

Co-authored-by: adapy-bundle-bot &lt;adapy-bundle-bot@users.noreply.github.com&gt; ([`64f33c6`](https://github.com/Krande/adapy/commit/64f33c6f7527beb37a2fc624870f2bb84b2c87fa))


## v0.177.1 (2026-11-27)

### Fix

* fix(clash): clash and selection-export routes read group members through provider grants (#610) ([`5506ed7`](https://github.com/Krande/adapy/commit/5506ed758da627bf65a338134a5e86eb73a8b3ac))


## v0.177.0 (2026-11-27)

### Feature

* feat: in-browser compute by default, opt-in worker pool access per user (#608) ([`f4c424b`](https://github.com/Krande/adapy/commit/f4c424b55afaed1b83830e2eb81d59f76bae13d0))


## v0.176.1 (2026-11-27)

### Fix

* fix(viewer): skip the auto-compile of an empty doc for every engine (#607)

Co-authored-by: Claude Opus 5.5 (1M context) &lt;noreply@anthropic.com&gt; ([`7c15cd2`](https://github.com/Krande/adapy/commit/7c15cd2e64ddd34e26d480fc8db1e1cf6e90e347))


## v0.176.0 (2026-11-26)

### Feature

* feat(viewer): per-structure origin in the cell builder (#600)

Co-authored-by: Claude Opus 5.5 (1M context) &lt;noreply@anthropic.com&gt; ([`b44b16f`](https://github.com/Krande/adapy/commit/b44b16f0267ca50bc36ffbbecab1da2c1733f7d1))


## v0.175.0 (2026-11-26)

### Feature

* feat(clash): complete the convex-contact check for in-process callers (#606)

Co-authored-by: adapy-bundle-bot &lt;adapy-bundle-bot@users.noreply.github.com&gt; ([`e1a7fc1`](https://github.com/Krande/adapy/commit/e1a7fc12fb8ac4124d693c58a20af6db79412581))


## v0.174.1 (2026-11-25)

### Fix

* fix: ada dev connections on plain ada-py, clash clicks open no panel, sharper contact criteria (#605)

Co-authored-by: adapy-bundle-bot &lt;adapy-bundle-bot@users.noreply.github.com&gt; ([`e438f68`](https://github.com/Krande/adapy/commit/e438f68de56ecfd2a825798be9b9592ee720ef49))


## v0.174.0 (2026-11-25)

### Feature

* feat: scope-gated plugins, turned on per scope or per user (plugin API 1.41.0) (#604)

Co-authored-by: adapy-bundle-bot &lt;adapy-bundle-bot@users.noreply.github.com&gt; ([`e035676`](https://github.com/Krande/adapy/commit/e0356769cd9ea973cd5f79875caa077c4851e449))


## v0.173.0 (2026-11-24)

### Feature

* feat(workers): job grants: remote workers get per-job storage access over NATS instead of storage keys (#603)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`06b5c0d`](https://github.com/Krande/adapy/commit/06b5c0d78ef31362a443e1336a932a22777906a8))


## v0.172.1 (2026-11-23)

### Fix

* fix: six small fixes (fem .odb suffix, config env parsing, CLI exit codes, OpenCourant exe lookup, kernel fixture contract) (#602)

Co-authored-by: Mistral Vibe &lt;vibe@mistral.ai&gt; ([`eacbbe3`](https://github.com/Krande/adapy/commit/eacbbe329d3e32a7bd505fbd3ae14c00c025dbdb))


## v0.172.0 (2026-11-23)

### Feature

* feat(viewer): visual effects at runtime for plugins (ctx.effects, plugin API 1.40.0) (#601)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt;
Co-authored-by: adapy-bundle-bot &lt;adapy-bundle-bot@users.noreply.github.com&gt; ([`ec58f24`](https://github.com/Krande/adapy/commit/ec58f242cb0ee86214c3dee1dfd2bec1dc2ba0a5))


## v0.171.0 (2026-11-23)

### Feature

* feat: precise timeline scrubbing; move runs between batches and delete runs or batches; robot bundles carry source files (#598)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt;
Co-authored-by: adapy-bundle-bot &lt;adapy-bundle-bot@users.noreply.github.com&gt; ([`a92d3e8`](https://github.com/Krande/adapy/commit/a92d3e8ef7a3e8b93e64a53ba18135931d8ec446))


## v0.170.0 (2026-11-23)

### Feature

* feat(viewer): visual effects as plain data (EffectSpec), drawn by the native viewport, with tone mapping, bloom, environment lighting and appearance presets (plugin API 1.38.0) (#597)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt;
Co-authored-by: adapy-bundle-bot &lt;adapy-bundle-bot@users.noreply.github.com&gt; ([`21f5460`](https://github.com/Krande/adapy/commit/21f54609abda2e6f6af173854246468e6de5bd9d))


## v0.169.3 (2026-11-23)

### Fix

* fix(storage): downloads start at once from a presigned URL instead of through the API (#596)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt;
Co-authored-by: adapy-bundle-bot &lt;adapy-bundle-bot@users.noreply.github.com&gt; ([`eb0399a`](https://github.com/Krande/adapy/commit/eb0399a241376dd06ce173a655679edc52354b02))


## v0.169.2 (2026-11-23)

### Fix

* fix(simulations): non-finite floats in run records no longer 500 the run routes (#595)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`9c095a9`](https://github.com/Krande/adapy/commit/9c095a997962afbbe04ba0c24568bd2392258f25))


## v0.169.1 (2026-11-22)

### Chore

* chore(docs): say what /api/settings/public.* answers without a database (#593) ([`aeb32a6`](https://github.com/Krande/adapy/commit/aeb32a6dc1c75cff395dd9887034beef21bb5f95))

### Fix

* fix(robot-bundles): stream bundle uploads and imports without local copies (#594)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`d39fec7`](https://github.com/Krande/adapy/commit/d39fec7e2783b8f380ef51b9b3f5547146491a95))


## v0.169.0 (2026-11-22)

### Feature

* feat: export and import robot assets as .adabots bundles (plugin API 1.37.0) (#592)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt;
Co-authored-by: adapy-bundle-bot &lt;adapy-bundle-bot@users.noreply.github.com&gt; ([`68607b6`](https://github.com/Krande/adapy/commit/68607b686c859254530cc2b6f9ea386e4a9071f5))


## v0.168.0 (2026-11-21)

### Feature

* feat: per-element associations of contacts, connections, welds and simulation runs (#591)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt;
Co-authored-by: adapy-bundle-bot &lt;adapy-bundle-bot@users.noreply.github.com&gt; ([`225ded1`](https://github.com/Krande/adapy/commit/225ded12868ab56b2868c211012e082f66e94cba))


## v0.167.0 (2026-11-21)

### Feature

* feat: construction modes, simulation batches and concurrent worker jobs (plugin API 1.35.0) (#590)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt;
Co-authored-by: adapy-bundle-bot &lt;adapy-bundle-bot@users.noreply.github.com&gt; ([`0a698fb`](https://github.com/Krande/adapy/commit/0a698fb856a750c7e94756d285e902d33762a489))


## v0.166.1 (2026-11-21)

### Fix

* fix(clash): the contact patch picks the incoming member, and a detail run welds each seam once (#588)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt;
Co-authored-by: adapy-bundle-bot &lt;adapy-bundle-bot@users.noreply.github.com&gt; ([`ef7715f`](https://github.com/Krande/adapy/commit/ef7715f3ba4c72971d23afc3e9715bc93fd4711e))


## v0.166.0 (2026-11-21)

### Feature

* feat(viewer): one overlay manager for what is drawn over the scene (#587)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt;
Co-authored-by: adapy-bundle-bot &lt;adapy-bundle-bot@users.noreply.github.com&gt; ([`6944e24`](https://github.com/Krande/adapy/commit/6944e2420c355da1ed01900e8a348eae14bef754))


## v0.165.0 (2026-11-21)

### Feature

* feat(scene): saved scene states; a detail model&#39;s Load restores its clash check (#586)

Co-authored-by: adapy-bundle-bot &lt;adapy-bundle-bot@users.noreply.github.com&gt; ([`feda6a2`](https://github.com/Krande/adapy/commit/feda6a240d6e9d7a5f256a0dd0b786c532a6867f))


## v0.164.4 (2026-11-20)

### Fix

* fix(viewer): FEA results shaded in the legend&#39;s hue with edge settings; WebGPU viewport lists results by file name and drops stale face highlights (#585)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt;
Co-authored-by: adapy-bundle-bot &lt;adapy-bundle-bot@users.noreply.github.com&gt; ([`133196e`](https://github.com/Krande/adapy/commit/133196e0c133638677fef4025121fd5a8824e356))


## v0.164.3 (2026-11-20)

### Fix

* fix(ci): the committed viewer bundle carries a stamp of its inputs, checked on every PR and rebuilt by a bot (#582)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt;
Co-authored-by: adapy-bundle-bot &lt;adapy-bundle-bot@users.noreply.github.com&gt; ([`7e53147`](https://github.com/Krande/adapy/commit/7e531479392d6bdf74e43a88657a8ee2c34108a9))


## v0.164.2 (2026-11-20)

### Fix

* fix(viewer): native builder parity with three.js, the renderer built from adacpp 0.44.0, nodal colour ranges with beam solids (#580)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`ff51ea5`](https://github.com/Krande/adapy/commit/ff51ea5b4562784911c23b403a8e327f5f59a8db))


## v0.164.1 (2026-11-20)

### Fix

* fix: weld labels on their line; clash jobs read provider-store members through grants; run outcome colour; ctx.scene.loadSavedGroup and Scene panel plugin tabs (plugin API 1.33.0) (#573)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`058ba62`](https://github.com/Krande/adapy/commit/058ba625f7e94ff1e1f1e0a186e06d5971706bb6))


## v0.164.0 (2026-11-20)

### Feature

* feat(viewer): the cell builder on the three.js-free viewport (#579)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`3f4cb95`](https://github.com/Krande/adapy/commit/3f4cb959a904a8db5e931897e4c8c8b0eebb7964))


## v0.163.0 (2026-11-20)

### Feature

* feat(viewer): core&#39;s modes as typed constants, their behaviour assigned per UI (plugin API 1.32.0) (#578)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`e41ad1d`](https://github.com/Krande/adapy/commit/e41ad1dd1d32686403dac810642ca77e9b7d74ca))


## v0.162.1 (2026-11-19)

### Fix

* fix: admin providers, in-browser FEM conversion and provider IFC sweeps (#576)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`dc0ba25`](https://github.com/Krande/adapy/commit/dc0ba2501bd45974ae6b7fb8209e2b43876dbf7b))


## v0.162.0 (2026-11-19)

### Feature

* feat(viewer): add and rename in the cell builder; what an engine&#39;s modifications editor needs (doc extras, selection boxes) (#567)

Co-authored-by: Claude Opus 5.5 (1M context) &lt;noreply@anthropic.com&gt;
Co-authored-by: krande &lt;kristoffer_andersen@outlook.com&gt; ([`fbe06f6`](https://github.com/Krande/adapy/commit/fbe06f67ce632a66897966eea2cc58fffc3fd6c0))


## v0.161.5 (2026-11-19)

### Fix

* fix: the job memory watchdog no longer counts reclaimable file-backed pages (#575) ([`230d110`](https://github.com/Krande/adapy/commit/230d110e69ac478ba3d9283faa082c344f32da82))


## v0.161.4 (2026-11-19)

### Fix

* fix: wait for the canvas before opening an FEA result pushed to the viewer (#574) ([`14ea94d`](https://github.com/Krande/adapy/commit/14ea94de949bd20d64dcc2ab082594f6f893394a))


## v0.161.3 (2026-11-19)

### Fix

* fix(viewer): one path clears the scene, plugin overlays included (plugin API 1.30.0); Inspect-built joints annotated on either viewport; bead-solid welds to IFC; drawing seams hide what is behind; r_inner in section dicts; OCC volume accuracy and absolute tessellation deflection (#572)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`fa7cc78`](https://github.com/Krande/adapy/commit/fa7cc787c642973a9d0cf54c9d1d3d38eb228795))


## v0.161.2 (2026-11-18)

### Fix

* fix(viewer): models loaded one after another keep their trees; a plugin highlights objects (1.29.0); joint tabs in the Connections panel (#565)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`98a38ca`](https://github.com/Krande/adapy/commit/98a38cab09f071f1bd9a7ff8da87636c37aaa936))


## v0.161.1 (2026-11-18)

### Fix

* fix(ci): every PR runs the full suite on a built viewer, fork or not; the branch tests run on main (#566)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`933c973`](https://github.com/Krande/adapy/commit/933c9730fca315ec7814dab73f4ee207ed363209))


## v0.161.0 (2026-11-18)

### Chore

* chore(deps): bump Krande/deputy from 0.9.0 to 0.10.0 in the dependencies group (#558)

Signed-off-by: dependabot[bot] &lt;support@github.com&gt;
Co-authored-by: dependabot[bot] &lt;49699333+dependabot[bot]@users.noreply.github.com&gt;
Co-authored-by: Kristoffer Andersen &lt;kristoffer_andersen@outlook.com&gt; ([`282b3ce`](https://github.com/Krande/adapy/commit/282b3ce56f1b22d13f99a753994c19b735970d12))

### Feature

* feat(viewer): a compile keeps the camera, the resized cell&#39;s dimensions, an orthographic view (#545)

Co-authored-by: Claude Opus 5.5 (1M context) &lt;noreply@anthropic.com&gt;
Co-authored-by: krande &lt;kristoffer_andersen@outlook.com&gt; ([`0bd1214`](https://github.com/Krande/adapy/commit/0bd12145bfe481e45928feb16f35a7769ebb2dc2))


## v0.160.1 (2026-11-18)

### Fix

* fix(sesam): leave out an RDRESCMB record that is no combination of the file&#39;s result cases (#557)

Co-authored-by: Claude Fable 5.1 &lt;noreply@anthropic.com&gt; ([`a902305`](https://github.com/Krande/adapy/commit/a902305be70c7a6dadca835a39a41394f7b10669))


## v0.160.0 (2026-11-18)

### Chore

* chore(refactor): split the largest backend and viewer files into modules (#563) ([`b79ac0c`](https://github.com/Krande/adapy/commit/b79ac0c4edacb8f5aaaac993338e3e479f4ac014))

### Feature

* feat(viewer): a plugin asks where two objects of the loaded models touch (plugin API 1.27.0) (#564)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`7a2cc7a`](https://github.com/Krande/adapy/commit/7a2cc7a0614342ad53da42ec8de814cd20521d57))


## v0.159.0 (2026-11-17)

### Feature

* feat(viewer): a plugin can take the scene&#39;s clicks (plugin API 1.26.0); a granted search hit can be shown and loaded (#561)

Co-authored-by: Claude Fable 5.2 &lt;noreply@anthropic.com&gt; ([`e1173a2`](https://github.com/Krande/adapy/commit/e1173a22a75ae88e84e67d6db85a05fba0cfa853))


## v0.158.0 (2026-11-16)

### Feature

* feat(viewer): choose which classic top bar buttons show; the row scrolls on a phone (#560)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`824fc03`](https://github.com/Krande/adapy/commit/824fc03316f870d1403a61596abc6a6c1c69b093))


## v0.157.1 (2026-11-16)

### Fix

* fix(viewer): themed simulation and connection panels; the connection builder builds only when asked (#559)

Co-authored-by: Claude Fable 5.2 &lt;noreply@anthropic.com&gt; ([`a76910a`](https://github.com/Krande/adapy/commit/a76910a4163fb6600e1965c4d40330d50e57fa17))


## v0.157.0 (2026-11-16)

### Feature

* feat: built-in specs and member lengths in the connection builder; straight weld seams in subjects (#556)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`6cf2fe7`](https://github.com/Krande/adapy/commit/6cf2fe70b3f83082801227e03c5583431871c65e))


## v0.156.0 (2026-11-15)

### Feature

* feat(connections): the connection builder works from the workers&#39; specs; curved and closed weld seams (#551)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`349967e`](https://github.com/Krande/adapy/commit/349967e1ed395ed3db6e9240f4b05514e6bbfefa))


## v0.155.0 (2026-11-15)

### Chore

* chore: wait for a reloaded page before resending the model; browser tests once, Linux only (#553)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`e48eb6a`](https://github.com/Krande/adapy/commit/e48eb6a3e2db7e5dd04132623590edfc6f4a536f))

### Feature

* feat(rest): a queue-less server runs conversions and bakes in its own environment (#549)

Co-authored-by: oleandor &lt;oleandor@gmail.com&gt;
Co-authored-by: Claude Opus 5.5 (1M context) &lt;noreply@anthropic.com&gt; ([`267e08c`](https://github.com/Krande/adapy/commit/267e08cb88f055c02ed53349f8996ebffa4b48e1))


## v0.154.0 (2026-11-14)

### Feature

* feat(rest): procedural models on a local viewer without database or queue (#539)

Co-authored-by: Claude Opus 5.5 (1M context) &lt;noreply@anthropic.com&gt;
Co-authored-by: krande &lt;kristoffer_andersen@outlook.com&gt; ([`2a0f87c`](https://github.com/Krande/adapy/commit/2a0f87c37c12eb42eb7750cc8ca07c0e74e3ec90))


## v0.153.0 (2026-11-13)

### Feature

* feat: run console, simulation subjects and remote hand-off; plugins pose loaded models (plugin API 1.21.0) (#547) ([`5f29cfb`](https://github.com/Krande/adapy/commit/5f29cfb9b829175aa4cfdb7416f7078f4bfeb446))


## v0.152.0 (2026-11-13)

### Feature

* feat: compact, scrolling runs list in the simulations panel; the docs image no longer asks for Abaqus and Sesam (#543)

Co-authored-by: Claude Fable 5.2 &lt;noreply@anthropic.com&gt; ([`5c9a0f5`](https://github.com/Krande/adapy/commit/5c9a0f544de0f0862b3e33c1aa57d5a5316dded6))


## v0.151.2 (2026-11-13)

### Fix

* fix(sat): pack SAB bodies in linear time (#540)

Co-authored-by: Claude Opus 5.5 (1M context) &lt;noreply@anthropic.com&gt;
Co-authored-by: Kristoffer Andersen &lt;kristoffer_andersen@outlook.com&gt; ([`2b9ffab`](https://github.com/Krande/adapy/commit/2b9ffab8d76da973494e149a1d1953e31352c50b))


## v0.151.1 (2026-11-13)

### Fix

* fix: layers added before the first model loads are drawn after it (#542)

Co-authored-by: Claude Fable 5.2 &lt;noreply@anthropic.com&gt; ([`f839f7a`](https://github.com/Krande/adapy/commit/f839f7a602d7714c8615e6a112aaab28ec7db427))


## v0.151.0 (2026-11-12)

### Feature

* feat(viewer): a simulation&#39;s open-result button can say the run is live while it is going (#541)

Co-authored-by: Claude Fable 5.2 &lt;noreply@anthropic.com&gt; ([`06bdc3d`](https://github.com/Krande/adapy/commit/06bdc3d7606b7a345b7f024929a1c92779a07476))


## v0.150.1 (2026-11-12)

### Fix

* fix(viewer): renderer switching keeps the model, WebGPU camera parity and 60 fps under a 3D mouse; a tabbed Settings window (#538)

Co-authored-by: Claude Fable 5.2 &lt;noreply@anthropic.com&gt; ([`482ac20`](https://github.com/Krande/adapy/commit/482ac20870ea73743cf25396dcde2df132b4bacc))


## v0.150.0 (2026-11-11)

### Chore

* chore(deps): ada-cpp 0.42 in the environments and the viewer&#39;s wasm base image (#536)

Co-authored-by: Claude Fable 5.2 &lt;noreply@anthropic.com&gt; ([`bdae94e`](https://github.com/Krande/adapy/commit/bdae94ea15d9a4c2d2fe5448992c8e1a3f870857))

### Feature

* feat(viewer): one look on every renderer: FEA colours that match the legend, appearance settings and a colour per object (#537)

Co-authored-by: Claude Fable 5.2 &lt;noreply@anthropic.com&gt; ([`fb70007`](https://github.com/Krande/adapy/commit/fb700070cdb2049f5cd7f2d0ee75ca8f217c6c72))


## v0.149.1 (2026-11-11)

### Fix

* fix(fem): a point mass on a plate or in a beam&#39;s span gets a node its elements hold (#534)

Co-authored-by: Claude Opus 5.5 (1M context) &lt;noreply@anthropic.com&gt;
Co-authored-by: Kristoffer Andersen &lt;kristoffer_andersen@outlook.com&gt; ([`988817a`](https://github.com/Krande/adapy/commit/988817a78d1a1e5bf65d41ee9b3049e212643f21))


## v0.149.0 (2026-11-11)

### Feature

* feat(viewer): three.js-free viewport matches three.js: shared scene frame, grid and camera; status in Options; stats panel; edges hide with their objects (#535)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`624ad0b`](https://github.com/Krande/adapy/commit/624ad0b4444fad02f6203d27bda819c89dd146cc))


## v0.148.0 (2026-11-11)

### Feature

* feat(connections): ada dev connections -- develop a connection library live in the studio (#525) ([`61fdec4`](https://github.com/Krande/adapy/commit/61fdec4eaf551074bfce221996a4be0d62ee124e))


## v0.147.0 (2026-11-11)

### Feature

* feat: layers that change over time, one playback clock and model animation on both viewports (#533)

Co-authored-by: Claude Fable 5.2 &lt;noreply@anthropic.com&gt; ([`bb3e297`](https://github.com/Krande/adapy/commit/bb3e297b7e4d1605a241a6cddc0b9f950c195ef9))


## v0.146.1 (2026-11-11)

### Fix

* fix: clickable line-drawn beams and edge fade on the three.js-free viewport, and links for any loaded model (#532)

Co-authored-by: Claude Fable 5.2 &lt;noreply@anthropic.com&gt; ([`5a96c12`](https://github.com/Krande/adapy/commit/5a96c126a7f2c4484238fb0e1fea979028f61c8e))


## v0.146.0 (2026-11-11)

### Feature

* feat: the last three.js-only viewer features on both viewports (#531)

Co-authored-by: Claude Fable 5.2 &lt;noreply@anthropic.com&gt; ([`654b6b9`](https://github.com/Krande/adapy/commit/654b6b95cbe0f09324c821d52bd2132062fd3118))


## v0.145.0 (2026-11-11)

### Feature

* feat: the rest of the viewer on both viewports, and a simulation provider seam (#530)

Co-authored-by: Claude Fable 5.2 &lt;noreply@anthropic.com&gt; ([`818d955`](https://github.com/Krande/adapy/commit/818d9553ad02e1f6608faa6266cd01dbd0ef10ff))


## v0.144.0 (2026-11-10)

### Feature

* feat: the viewer&#39;s panels, results and tools shared by both viewports, and faster model loads (#529)

Co-authored-by: Claude Fable 5.2 &lt;noreply@anthropic.com&gt; ([`d97c9f3`](https://github.com/Krande/adapy/commit/d97c9f31e1782d64a797a0d1830b3d811187da5d))


## v0.143.0 (2026-11-10)

### Feature

* feat: configurable camera controls, and commands, camera and sections shared by both viewports (#528)

Co-authored-by: Claude Fable 5.2 &lt;noreply@anthropic.com&gt; ([`6109ebf`](https://github.com/Krande/adapy/commit/6109ebf29dbcdd91798da51823d9d0eeab2f8b43))


## v0.142.1 (2026-11-10)

### Fix

* fix: skip geometry that fails to tessellate, and make Kill on a load operation cancel it (#527) ([`3c75cf9`](https://github.com/Krande/adapy/commit/3c75cf946c74f1cdca50e77d248563201493ee2d))


## v0.142.0 (2026-11-10)

### Feature

* feat: WebGPU renderer parity, a WebGPU-only mode and a three.js-free viewport (#526)

Co-authored-by: Claude Fable 5.2 &lt;noreply@anthropic.com&gt; ([`7213ce9`](https://github.com/Krande/adapy/commit/7213ce91f2137b5e46b32e6ccec763bf394e501d))


## v0.141.0 (2026-11-10)

### Feature

* feat(viewer): read the 3D mouse over the Gamepad API, no prompt (#524)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`c624be8`](https://github.com/Krande/adapy/commit/c624be87198fd8b6a95ce4c4691708dc4c31d86c))


## v0.140.0 (2026-11-10)

### Chore

* chore: tidy vocabulary gates, fixtures and docs wording (#523)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`027d9d6`](https://github.com/Krande/adapy/commit/027d9d62c694057f05eebf7e04fb97bce555e5b2))

### Feature

* feat(fem): add NAFEMS LE1 and LE10 and cantilever closed forms to the verification report (#518)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`8937a3b`](https://github.com/Krande/adapy/commit/8937a3b0d1c06309558f1a22dbff865665329943))


## v0.139.7 (2026-11-10)

### Fix

* fix(docs,frontend): tighten docs server path containment and bump qs to 6.16.1 (#522) ([`45cd50d`](https://github.com/Krande/adapy/commit/45cd50d987d5b68b21e990c3db1208e644b66e5a))


## v0.139.6 (2026-11-09)

### Fix

* fix(cli): document the exit-code contract and correct three exit codes (#521)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`d1743fa`](https://github.com/Krande/adapy/commit/d1743fa0165595f5624284dbe2d9cfda70eaed58))


## v0.139.5 (2026-11-09)

### Fix

* fix(calculix): write three-node circular and flat-bar beams (#520)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`2c5c1b9`](https://github.com/Krande/adapy/commit/2c5c1b9bae0b3689e5ee5ad2e725a34b3800bc80))


## v0.139.4 (2026-11-09)

### Chore

* chore: drop the tests-adacpp environment (#517)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`5954af1`](https://github.com/Krande/adapy/commit/5954af17a5421b940354b578195e93f6a0cda2db))

### Fix

* fix: resolve FE solver executables from Config first (#519)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`c4262bf`](https://github.com/Krande/adapy/commit/c4262bfe875f6f4a455a40f4e3768e495864532a))


## v0.139.3 (2026-11-09)

### Fix

* fix(config): honour ADA_CONFIG_FILE and survive a deleted working directory (#516)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`3cda057`](https://github.com/Krande/adapy/commit/3cda05729657d271da33d655856f66d8fddf1c45))


## v0.139.2 (2026-11-09)

### Fix

* fix: build the frontend on Node 24 everywhere (#515)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`64882ca`](https://github.com/Krande/adapy/commit/64882cae0777e4d82a2e41697f8dacf0326f5e9f))


## v0.139.1 (2026-11-09)

### Fix

* fix(worker): retry asking the stream which pools hold jobs after a failed ask (#514) ([`99c4ba3`](https://github.com/Krande/adapy/commit/99c4ba39fe35d53846bf327bc0d5fe18703105d4))


## v0.139.0 (2026-11-09)

### Feature

* feat(viewer): more generic UI in core, editable shortcuts, UI freeze, and remove the node editor (#512)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`8b75af1`](https://github.com/Krande/adapy/commit/8b75af1234988feb41175e8af2e431cdc46379fc))


## v0.138.7 (2026-11-09)

### Fix

* fix: refuse FEM formats with no writer and export missing API names (#513)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`65af708`](https://github.com/Krande/adapy/commit/65af708e2df3ddcbc8858d28475a30ff069c5524))


## v0.138.6 (2026-11-09)

### Fix

* fix: require Python 3.11 and reject a viewer bundle without the WebGPU renderer (#511)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`c6d3b13`](https://github.com/Krande/adapy/commit/c6d3b134f323517a34dd2534b92b16c0c1b67e5f))


## v0.138.5 (2026-11-09)

### Fix

* fix: keep to_ifc&#39;s native writer off ifcopenshell.validate and accept any PathLike in from_fem (#510)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`112d36b`](https://github.com/Krande/adapy/commit/112d36b3a3f26b71f2a1930614478c4231ed2a98))


## v0.138.4 (2026-11-09)

### Fix

* fix: refuse unknown FEM formats by name, share one step2glb error, drop dead code (#509)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`ee0b995`](https://github.com/Krande/adapy/commit/ee0b99570abe0711d428543eb469d2e34ec240bd))


## v0.138.3 (2026-11-09)

### Fix

* fix(fem): a beam with no offset has its centroid on the node line; top of steel is flush top (#508) ([`989459a`](https://github.com/Krande/adapy/commit/989459ab6ff91795896e83c0f4eeef5391f05931))


## v0.138.2 (2026-11-09)

### Fix

* fix(fem): concept loads by their own part, Code_Aster pressures and eccentric beams, faster meshing (#503)

Signed-off-by: dependabot[bot] &lt;support@github.com&gt;
Co-authored-by: Claude Opus 5.5 (1M context) &lt;noreply@anthropic.com&gt;
Co-authored-by: krande &lt;kristoffer_andersen@outlook.com&gt;
Co-authored-by: dependabot[bot] &lt;49699333+dependabot[bot]@users.noreply.github.com&gt; ([`9856a00`](https://github.com/Krande/adapy/commit/9856a0045f5be0175e03d9da61bd16690afe145d))


## v0.138.1 (2026-11-09)

### Fix

* fix: require paradoc 0.12 for the report&#39;s 3D view (#507)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`458ca14`](https://github.com/Krande/adapy/commit/458ca141bccf37b2765e79a2586a2f62cb93043a))


## v0.138.0 (2026-11-09)

### Feature

* feat: solver parity for Sestra, Code_Aster and CalculiX decks (#502)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`05a19d4`](https://github.com/Krande/adapy/commit/05a19d4e9bcb6fe32b2e54dc6d7ee2fed76e8915))


## v0.137.2 (2026-11-08)

### Fix

* fix(fem): carry beam justification into FEM eccentricities (GeniE flush alignment) (#505) ([`d181393`](https://github.com/Krande/adapy/commit/d1813933235c6acae5dd330e2aea30a3cb58cf23))


## v0.137.1 (2026-11-08)

### Fix

* fix(docs): replace dead Code Aster links with current official and conda-forge sources (#504) ([`7f94be2`](https://github.com/Krande/adapy/commit/7f94be23cf30805478941db0197691b4d59c837d))


## v0.137.0 (2026-11-06)

### Feature

* feat(viewer): desktop-style UI features in core, pop-out panels, and ada desktop dev mode, remote servers and SSO (#501)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`841d262`](https://github.com/Krande/adapy/commit/841d2621926f80444d3dd9576bee03f3b956b800))


## v0.136.0 (2026-11-06)

### Feature

* feat(fem): derived von Mises is the postprocessor&#39;s nodal average, with configurable averaging limits (#500)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`4d66b76`](https://github.com/Krande/adapy/commit/4d66b76bfaf92ab8299c18a06a7a0ab5b36eeca9))


## v0.135.0 (2026-11-06)

### Feature

* feat(results): a format-neutral FEA result via ada.from_fem_res(lazy=True) for Sesam SIN and Code_Aster RMED; to_fem always returns an FEAResult (#498)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`32aade1`](https://github.com/Krande/adapy/commit/32aade1d2c669e5fdf589e9eebbfcc281e6581e9))


## v0.134.0 (2026-11-06)

### Feature

* feat(frontend): panel system phases 2-3, split grid, composed UI shells and staged-file cleanup (#495)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`3adf973`](https://github.com/Krande/adapy/commit/3adf97309ffb0626e672043ad2d1f0e7f6203c8a))


## v0.133.0 (2026-11-05)

### Feature

* feat(code_aster): results as a Sesam SIN, a drop-in for Sestra&#39;s; read MED cell fields in MED&#39;s own layout (#497)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`c91a2d0`](https://github.com/Krande/adapy/commit/c91a2d0b6fa97cbfac8417e7b3c9b9f5afec7147))


## v0.132.0 (2026-11-05)

### Chore

* chore(frontend): layout snapshot comparison scripts (#490) ([`6db55b7`](https://github.com/Krande/adapy/commit/6db55b7d9bef8049d59a60dd3529d94c3e1a572b))

### Feature

* feat(frontend): panel registry, layout host and undockable classic panels (panel system phases 0-2a) (#491) ([`3f95162`](https://github.com/Krande/adapy/commit/3f951623f56cd21a4c19cd6304d72ed43ab20620))


## v0.131.0 (2026-11-04)

### Feature

* feat(cellbuilder): per-group visibility, colour and build switch; Sesam, Code_Aster and topology fixes (#487) ([`b020656`](https://github.com/Krande/adapy/commit/b020656453a63bbab28cbce4a87f5bdd077e3b44))


## v0.130.0 (2026-11-04)

### Feature

* feat(jobs,sweeps): extend a running job&#39;s time limit, re-queue failed sweep items, per-worker sweep toast (#482) ([`ef36966`](https://github.com/Krande/adapy/commit/ef3696604703d1c2b01b95a1a0d7aabbee00be1c))


## v0.129.1 (2026-11-02)

### Fix

* fix(viewer): beam-solid edges for every format, WebGPU renderer in the single-file viewer (#481)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`e6558cc`](https://github.com/Krande/adapy/commit/e6558cc5d6c1b43f165c7538e33830bb15a3cb33))


## v0.129.0 (2026-11-01)

### Feature

* feat: smooth FEA transient playback with recorded frames, beam-solid rotation and edges (#480)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`7e3b9b0`](https://github.com/Krande/adapy/commit/7e3b9b0fcf16d08930f28cdc7995c9e000c58da7))


## v0.128.0 (2026-10-31)

### Feature

* feat(dev): wdev serves current adacpp wasm, the WebGPU renderer included (#479)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`ddb5e06`](https://github.com/Krande/adapy/commit/ddb5e066598edd7d6d6833269e1668c9e1515330))


## v0.127.0 (2026-10-31)

### Feature

* feat: provider data in one admin-run store read through grants, element-level apply-changes, parallel multi-target sweeps (#475)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`f564a3c`](https://github.com/Krande/adapy/commit/f564a3c819bf1cbf922e99489a0f98e0bb072ce7))


## v0.126.0 (2026-10-31)

### Feature

* feat: plugin API 1.11: the unpainted FEA model&#39;s colour; labels cut whole at section planes (#478)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`fe79dd1`](https://github.com/Krande/adapy/commit/fe79dd1b9cb5dd171cda73dca3a2740a47f0ed24))


## v0.125.0 (2026-10-31)

### Feature

* feat: installed viewer bundles, selectable with --viewer / ADA_VIEWER_BUNDLE (#477)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`ef8952f`](https://github.com/Krande/adapy/commit/ef8952fe972925b6ec9fe40f810bc9a3dd416e02))


## v0.124.0 (2026-10-31)

### Feature

* feat: view verbs for plugins: undeformed shape, camera framing, face search (#476)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`b967c9a`](https://github.com/Krande/adapy/commit/b967c9ac894359e17274f572c80bec1c6c83fd89))


## v0.123.0 (2026-10-30)

### Feature

* feat: WebGPU renderer in Ada Studio, renderer-neutral plugin scene verbs, FEA viewer and worker fixes (#473)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`1cdbfe0`](https://github.com/Krande/adapy/commit/1cdbfe0902b1a273853814cfdb1ea33cfda13128))


## v0.122.1 (2026-10-30)

### Fix

* fix(fea): stream a compact FEA manifest, decode while downloading, show the mesh first (#474) ([`4ba35b2`](https://github.com/Krande/adapy/commit/4ba35b228583af31c1dd97901b893c8dffa11118))


## v0.122.0 (2026-10-29)

### Feature

* feat: viewer box requests by site, export options and valid IFC, attribute/relation seams, streamed SIN compare (folds #469, #470, #471) (#472)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`4b986d6`](https://github.com/Krande/adapy/commit/4b986d64ce4fcbcea78a4059175efb477c7cd04b))


## v0.121.1 (2026-10-27)

### Fix

* fix(viewer): key scans no longer leave NATS consumers behind (#468) ([`57bd345`](https://github.com/Krande/adapy/commit/57bd3452dc56bd0821fdd1fabb1f904a54b0ff2b))


## v0.121.0 (2026-10-27)

### Feature

* feat: FEA results in the CLI, colour scale over what is shown, optional 3D-mouse roll (#467)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`5563d7e`](https://github.com/Krande/adapy/commit/5563d7e51a5c64ad8bb4243e8b81f16ef8b3cf16))


## v0.120.1 (2026-10-27)

### Fix

* fix: ada.__version__ honours ADAPY_VERSION and reads pyproject off a source copy (#466)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`99d06e2`](https://github.com/Krande/adapy/commit/99d06e282cd97981d26891973bfeab2d4f8ebe62))


## v0.120.0 (2026-10-26)

### Feature

* feat: Sesam superelement assemblies, faster SIN reading, and FEAResult.show() streaming over the websocket (#465)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`27feeb4`](https://github.com/Krande/adapy/commit/27feeb43f1d158e5e136df2ae588879578c6fa0e))


## v0.119.1 (2026-10-26)

### Fix

* fix(curves, beams): bends around a straight-run point, closed-path sweeps, profile vertices, and a lost closing corner (#463)

Co-authored-by: Claude Sonnet 5.5 &lt;noreply@anthropic.com&gt; ([`ac2c400`](https://github.com/Krande/adapy/commit/ac2c40057bc2565a283b595bc67466527fe96979))


## v0.119.0 (2026-10-24)

### Feature

* feat: a core convex-contact clash checker, measured by adacpp (#457)

Signed-off-by: dependabot[bot] &lt;support@github.com&gt;
Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt;
Co-authored-by: dependabot[bot] &lt;49699333+dependabot[bot]@users.noreply.github.com&gt; ([`5a2969e`](https://github.com/Krande/adapy/commit/5a2969e32096b3865606fbd5112c08dec959b753))


## v0.118.3 (2026-10-19)

### Fix

* fix(gxml): write CIRCULAR sections instead of dangling section_ref (#462) ([`b2d689b`](https://github.com/Krande/adapy/commit/b2d689bd549cf194ead26f6cc8c1df2204631daa))


## v0.118.2 (2026-10-19)

### Fix

* fix(fem): read a shell surface side one way in every writer, so SNEG is not written as SPOS (#461) ([`1edb813`](https://github.com/Krande/adapy/commit/1edb8133b23497e818d9af4975247678de0e323d))


## v0.118.1 (2026-10-19)

### Fix

* fix(verification): show the adapy version on the report&#39;s first page (#459) ([`f806430`](https://github.com/Krande/adapy/commit/f80643099220fbd658882ba4b8eca2d4843c52d1))


## v0.118.0 (2026-10-16)

### Feature

* feat: membrane, truss and cable FEM theories, fluid cavities and ada.drawings (#458)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`6b66c62`](https://github.com/Krande/adapy/commit/6b66c628105e5165f9d72d18fc3b2816d6a141ca))


## v0.117.0 (2026-10-15)

### Feature

* feat(search): attribute search window, exclusions, merged and mesh exports with a per-hit gallery; FEM concepts (#456) ([`1232487`](https://github.com/Krande/adapy/commit/12324875b4392b0adcf1d99d252b0cb4d5458c00))


## v0.116.0 (2026-10-12)

### Feature

* feat: provider sweeps, attribute index and search, search-result IFC export, Database admin (#455)

Signed-off-by: dependabot[bot] &lt;support@github.com&gt;
Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt;
Co-authored-by: dependabot[bot] &lt;49699333+dependabot[bot]@users.noreply.github.com&gt; ([`d5e23e3`](https://github.com/Krande/adapy/commit/d5e23e3196696fae963a827d64a0d5a74d971980))


## v0.115.2 (2026-10-09)

### Fix

* fix(calculix,code_aster): correct beam sections, every step and load, load cases, prescribed displacements, named solver failures (#449)

Co-authored-by: Claude Opus 5.5 (1M context) &lt;noreply@anthropic.com&gt;
Co-authored-by: Kristoffer Andersen &lt;kristoffer_andersen@outlook.com&gt; ([`f1aab89`](https://github.com/Krande/adapy/commit/f1aab89250b99564b9d9e002db5812be4ac0e947))


## v0.115.1 (2026-10-09)

### Fix

* fix: the docs image copies the meshing figures&#39; script; PRs build the docs image (#451)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`476c996`](https://github.com/Krande/adapy/commit/476c996189fbdc1f5ddf35e5f77ea322ca1847f6))


## v0.115.0 (2026-10-09)

### Feature

* feat: mesh overrides that conform to their neighbours; merge_coincident and mass-cog fixes; licence-safe doc builds (#450) ([`0d7484b`](https://github.com/Krande/adapy/commit/0d7484b7441c75e98530efbdd46c040b36aafe70))


## v0.114.0 (2026-10-09)

### Feature

* feat: per-token CLI revocation, provider schedules and change checks, External Models retired, no npm workspaces (#447) ([`13b01e5`](https://github.com/Krande/adapy/commit/13b01e513f8396415d54e4be448b819981b7e099))


## v0.113.1 (2026-10-09)

### Fix

* fix(fem): fea_execute_dir runs, multi-part models keep supports and loads, Code_Aster concept names (#443)

Co-authored-by: Claude Opus 5.5 (1M context) &lt;noreply@anthropic.com&gt;
Co-authored-by: krande &lt;kristoffer_andersen@outlook.com&gt; ([`2b9b549`](https://github.com/Krande/adapy/commit/2b9b549f1117e14ad26a513b442ed9dceaa5cf0e))


## v0.113.0 (2026-10-09)

### Feature

* feat(sesam): read a SIN&#39;s superelement hierarchy and open a chosen superelement (#444)

Co-authored-by: Claude Opus 5.5 (1M context) &lt;noreply@anthropic.com&gt;
Co-authored-by: Kristoffer Andersen &lt;kristoffer_andersen@outlook.com&gt; ([`0c7769d`](https://github.com/Krande/adapy/commit/0c7769d95d89b70ddd93904a9dd4d193ddc44d99))


## v0.112.0 (2026-10-09)

### Chore

* chore(test): neutral test data -- no local paths, user or host names (#446)

Co-authored-by: Claude Opus 5.5 (1M context) &lt;noreply@anthropic.com&gt; ([`e0b475e`](https://github.com/Krande/adapy/commit/e0b475e9de6f0692c3e3ef4af44f46ef1c0d2eae))

### Feature

* feat: native STEP/IFC-&gt;GLB in the browser across several workers (#445)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`638bdcc`](https://github.com/Krande/adapy/commit/638bdcc4cdb5186b78c65a2fbfa0672ad7654b00))


## v0.111.0 (2026-10-09)

### Feature

* feat(gxml): GeniE supports, concept loads to FE, binary ACIS workspaces, and plates that round-trip (#435)

Co-authored-by: Claude Opus 5.5 (1M context) &lt;noreply@anthropic.com&gt;
Co-authored-by: Kristoffer Andersen &lt;kristoffer_andersen@outlook.com&gt; ([`ba3b4bc`](https://github.com/Krande/adapy/commit/ba3b4bcfd5b15231a4b093fd7f4f23fa24bcad8b))


## v0.110.0 (2026-10-08)

### Feature

* feat: Scene tree menu and visibility, sets edited in the tree, provider display names, empty-build answers, one audit issue per failure (#442)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`1600e98`](https://github.com/Krande/adapy/commit/1600e98881488b3277b35ab1a432e6cf9457a5f1))


## v0.109.0 (2026-10-08)

### Feature

* feat: Abaqus results through a versioned SQLite schema, and a repo tidy-up (#441)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`a7fe091`](https://github.com/Krande/adapy/commit/a7fe091d9749328dbdbb3e2aa84328bc711d2f38))


## v0.108.0 (2026-10-08)

### Feature

* feat(viewer): model properties in their own colours, never the default result, read from the model&#39;s own scope (#433)

Co-authored-by: Claude Opus 5.5 (1M context) &lt;noreply@anthropic.com&gt; ([`b213d9e`](https://github.com/Krande/adapy/commit/b213d9ed45cf7fff334a1a2e610cd0b496dc124f))


## v0.107.3 (2026-10-08)

### Fix

* fix(sesam): key the results mesh by internal numbers, show external ones (#432)

Co-authored-by: Claude Opus 5.5 (1M context) &lt;noreply@anthropic.com&gt;
Co-authored-by: Kristoffer Andersen &lt;kristoffer_andersen@outlook.com&gt; ([`403612e`](https://github.com/Krande/adapy/commit/403612eb03b6eca170106c77e92f7b8ea7735dd6))


## v0.107.2 (2026-10-08)

### Fix

* fix(sections): torsion constants, torsion moduli and shear centres match GeniE (flat bar Ix was 58x high) (#440)

Co-authored-by: Claude Opus 5.5 (1M context) &lt;noreply@anthropic.com&gt;
Co-authored-by: Kristoffer Andersen &lt;kristoffer_andersen@outlook.com&gt; ([`f9dc389`](https://github.com/Krande/adapy/commit/f9dc3896649fa7bf247b1f3ecc41cb7131e390e4))


## v0.107.1 (2026-10-07)

### Chore

* chore: move the docs site to Zensical, add architecture, Ada Studio and procedural modelling pages (#439) ([`e1e4381`](https://github.com/Krande/adapy/commit/e1e4381bee44ed64cb804d3622cd464b604f97f6))

### Fix

* fix(sections): shear areas and static moments match GeniE (IPE300 Sharz was 4x low) (#437)

Co-authored-by: Claude Opus 5.5 (1M context) &lt;noreply@anthropic.com&gt;
Co-authored-by: Kristoffer Andersen &lt;kristoffer_andersen@outlook.com&gt; ([`d3337f4`](https://github.com/Krande/adapy/commit/d3337f4b32180b924c3a665ee4bd16ecb9961b25))


## v0.107.0 (2026-10-07)

### Feature

* feat(assets): Sources tab follow-ups -- one Options panel, Load set asks first, leaf counts, one error toast; retire the External models panel (#438)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`104d41a`](https://github.com/Krande/adapy/commit/104d41a01b2e8788d051fbfdf265ee4499443c8c))


## v0.106.0 (2026-10-07)

### Feature

* feat: OpenCourant explicit dynamics format, time-history playback and animation export (#436)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`eb6a696`](https://github.com/Krande/adapy/commit/eb6a69636e017183ae105d120e2a9c55c9f094b9))


## v0.105.0 (2026-10-05)

### Feature

* feat(assets): tree sets and provider options in the Sources tab (#431)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`ec6b2fe`](https://github.com/Krande/adapy/commit/ec6b2feca61aa50837b82759e6e56fbe453ebf00))


## v0.104.0 (2026-10-05)

### Feature

* feat: recheck audit issues and close them when fixed; send the bearer token for asset GLB loads (#430)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`f6f4152`](https://github.com/Krande/adapy/commit/f6f415253ec6ce47e8647309bcfd2de87be0a9b3))


## v0.103.0 (2026-10-03)

### Feature

* feat: rename the frontend to Ada Studio; ADA = Advanced Design &amp; Analysis (#429)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`aa1a9e7`](https://github.com/Krande/adapy/commit/aa1a9e75a585731bb0259d484fab15d752582ada))


## v0.102.0 (2026-10-02)

### Feature

* feat(clash): selectable clash checkers, saved groups as clash targets, a geometry-provider choice, and a geometry roll-up for the asset tree (#428)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`05cd8ce`](https://github.com/Krande/adapy/commit/05cd8ce35250ffab4d85c2c32ee0bc02e672fef7))


## v0.101.0 (2026-10-02)

### Feature

* feat: Code_Aster 3D_SI and Sesam solids; configurable beam-end support; security fixes; docs cleanup (#426)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`b303b9a`](https://github.com/Krande/adapy/commit/b303b9ab68b73f1a65e02b306664ae7cb5c51cb0))


## v0.100.0 (2026-10-01)

### Feature

* feat: provider collections per scope, request and rescan from the browser, and a redrawn asset tree (#421)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`2c5c20e`](https://github.com/Krande/adapy/commit/2c5c20ebbcaeeff91db1cf4f5f96495982d2675d))


## v0.99.0 (2026-10-01)

### Feature

* feat(viewer): a local viewer can be stopped from its page, a deployment never (#425)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt;
Co-authored-by: Kristoffer Andersen &lt;kristoffer_andersen@outlook.com&gt; ([`38dc313`](https://github.com/Krande/adapy/commit/38dc3131ad5be1e1c0246d9e8f7359f6715c3270))


## v0.98.0 (2026-10-01)

### Feature

* feat: cache Abaqus/Sestra mode shapes and modal mass in the FEA verification report (#422)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`b3ca006`](https://github.com/Krande/adapy/commit/b3ca00668530e1eac239349561a9f0b27cfb8fbd))


## v0.97.0 (2026-10-01)

### Feature

* feat: support ifcopenshell 0.9 alongside 0.8 (#423)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`915c834`](https://github.com/Krande/adapy/commit/915c834d498e4e49c78dfb101d7f08e636421764))


## v0.96.0 (2026-09-30)

### Feature

* feat(gxml): read GeniE concept loads, and fix four GeniE round-trip defects (#420)

Co-authored-by: Claude Opus 5.5 (1M context) &lt;noreply@anthropic.com&gt;
Co-authored-by: Kristoffer Andersen &lt;kristoffer_andersen@outlook.com&gt; ([`f058e54`](https://github.com/Krande/adapy/commit/f058e54c608cf2e80089b14c11efa71cfa9f508a))


## v0.95.3 (2026-09-30)

### Fix

* fix(sesam): read type blocks whose header records a grown table; bake chosen steps with progress (#424)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`fe65d00`](https://github.com/Krande/adapy/commit/fe65d00de26b7ec239852ea32cddece24b443214))


## v0.95.2 (2026-09-28)

### Fix

* fix: FEA report — fix Windows build and wrong Sesam/Abaqus results, add DOCX/PDF downloads and per-view 3D state (#415)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`275c79d`](https://github.com/Krande/adapy/commit/275c79d3fe177fa0de13f72ee90dba0e0e5380cf))


## v0.95.1 (2026-09-28)

### Fix

* fix(sesam): superpose combinations with complex basic cases and phase angles (#418)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`217e486`](https://github.com/Krande/adapy/commit/217e4866466a39a11a8710891b69524e96714ac9))


## v0.95.0 (2026-09-28)

### Feature

* feat: address a clash check by published asset node (#416)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`d8cad15`](https://github.com/Krande/adapy/commit/d8cad15ebc05126cb856cad7bcfda71e26d00196))


## v0.94.1 (2026-09-28)

### Fix

* fix: one rigid placement convention, pinned beam ends that rotate, and curve/rigid-link supports (#417)

Signed-off-by: dependabot[bot] &lt;support@github.com&gt;
Co-authored-by: dependabot[bot] &lt;49699333+dependabot[bot]@users.noreply.github.com&gt; ([`3b9b11a`](https://github.com/Krande/adapy/commit/3b9b11a76b3c55ff2617bcdbf5b1b8a249335a0a))


## v0.94.0 (2026-09-28)

### Chore

* chore: plate results in the verification report, a per-mode appendix, and FEM PR tests on Linux + Windows (#411)

Co-authored-by: Claude Opus 5.5 &lt;noreply@anthropic.com&gt; ([`b30f8f6`](https://github.com/Krande/adapy/commit/b30f8f65de17fdc770c615e576dc737add0ac432))

### Feature

* feat(fem): concept constraints become boundary conditions, and a moved or rotated part meshes where it is (#414) ([`dd7c8d4`](https://github.com/Krande/adapy/commit/dd7c8d475c43f42e36aac8298500aa8094b04362))


## v0.93.1 (2026-09-27)

### Fix

* fix(gxml, sat): an HP section keeps its flange on read, and a plate outline keeps its start vertex through the SAT (#406)

Co-authored-by: Claude Fable 5.1 &lt;noreply@anthropic.com&gt;
Co-authored-by: Kristoffer Andersen &lt;kristoffer_andersen@outlook.com&gt; ([`53b6b9d`](https://github.com/Krande/adapy/commit/53b6b9d3e9c366db030d725e6537874896aadd14))


## v0.93.0 (2026-09-27)

### Feature

* feat(sesam): read BNDISPL and BEUSLO, so a settlement and a pressure survive the way back (#408)

Co-authored-by: Claude Fable 5.1 &lt;noreply@anthropic.com&gt; ([`1ec5167`](https://github.com/Krande/adapy/commit/1ec516746c738581316a7eb0cf73e5f3d3b8a0a0))


## v0.92.0 (2026-09-27)

### Feature

* feat: fold the FEA format work into one, drop the Abaqus/CAE stack, and verify plates through decks (#407)

Folds the six format-level FEA PRs into one, drops the Abaqus/CAE stack, and gives the verification
report a plate case built through the deck writers.

Folded: #394 (*Tie -&gt; BLDEP facet interpolation), #395 (Sesam super element number), #396 (a
symmetric section&#39;s zero product of inertia), #399 (.gnx as a first-class format), #400 (Sesam
settlement, one BLDEP term per dof pair, instance-qualified *MPC), #404 (surface pressure as BEUSLO).

Dropped: #398, #401, #402, #403, #405 -- src/ada/cadit/cae, Part.to_abaqus_cae_script, its tests and
verification/genie_vs_abaqus, which drives `abaqus cae noGUI=`. adapy supports formats, not APIs into
proprietary software, and a verification entry only a CAE licence can reproduce verifies nothing
anyone can check. Salvaged from it, because it is format-level: a T-profile now reaches an Abaqus
*Beam Section as section=I with the bottom flange zeroed (it had no mapping at all), and Calculix
converts a T to a general section as it already did an I.

New: the plate strip case -- an ada.Plate meshed by the meshing module (gmsh), written as a deck per
solver, checked against 5 q L^4 / (384 D) and f_n = n^2 pi / (2 L^2) sqrt(D / (rho t)). Code_Aster
lands on the eigen closed form to six digits.

Writer gaps it exposed, each found by running it rather than reading:

* Calculix had no pressure load at all; it now writes *DLOAD ... P. Measured on ccx 2.23 that P, P1
  and P2 are bit-identical on a shell, so the label carries no face and only the sign can.
* Code_Aster&#39;s pressure had never run: FORCE_FACE with FY is a traction along global Y, not a normal
  pressure, and GROUP_MA named the surface, which has no MED counterpart -- every attempt stopped at
  &lt;EXCEPTION&gt; &lt;MODELISA7_77&gt;. Now FORCE_COQUE=_F(PRES=...) over the element sets, via the new shared
  ada.fem.surfaces.pressure_elsets.
* Code_Aster refused any eigenvalue analysis with more than one Bc; ASSEMBLAGE&#39;s CHARGE takes a tuple.
* The Sesam BEUSLO pressure sign was inverted relative to Abaqus, Calculix and Code_Aster. The
  reference it was tuned against applied its load along global -z on the grounds that -z was
  &#34;against the plate&#39;s +z normal&#34;; the strip&#39;s element normals are all -z (measured, all 128), so the
  reference ran along the normal and the test that pinned it never checked which face was named.
  Code_Aster reproduces the Sestra magnitude to eight digits with the opposite sign. The measured
  Sestra numbers are kept exactly as measured; only which face they belong to changed. The Sestra leg
  runs only where Sestra is installed, so a licensed re-run remains the confirmation worth having.

Co-Authored-By: oleandor &lt;oleandor@gmail.com&gt;
Co-Authored-By: Claude Fable 5.1 &lt;noreply@anthropic.com&gt;
Co-Authored-By: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt;
Claude-Session: https://claude.ai/code/session_01KXGBkUbGK6oYWxm5R2WYVB ([`eae9066`](https://github.com/Krande/adapy/commit/eae906610fc80675f9c1b66c06328d765efa2a2f))


## v0.91.1 (2026-09-26)

### Fix

* fix(fem): a *Tie&#39;s dependent side is the one the deck names first, and four quiet constraint drops (#393)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`b21c4d3`](https://github.com/Krande/adapy/commit/b21c4d35b65df0e77df0ee312d9d5fa1586bd9cd))


## v0.91.0 (2026-09-26)

### Feature

* feat: concept objects from a provider, and a clash check that starts from a node (#397)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`7062524`](https://github.com/Krande/adapy/commit/706252468fc493362d4920232f0742c15a825f97))


## v0.90.0 (2026-09-26)

### Feature

* feat(abaqus): one grammar for reading and writing; full round-trip coverage, Abaqus and Sesam (#386)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`f950c6d`](https://github.com/Krande/adapy/commit/f950c6dad67eaa0b10aa2e992180f6218881fc79))


## v0.89.0 (2026-09-26)

### Feature

* feat: registerAssetTreeClient (#392)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`b4782a4`](https://github.com/Krande/adapy/commit/b4782a42162fa3ce74029e9d353c8b6fce917d00))


## v0.88.0 (2026-09-25)

### Feature

* feat: read an IFC&#39;s members natively for a clash check (#391)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`2f5f0b3`](https://github.com/Krande/adapy/commit/2f5f0b33c430d366d0218c745c9e722bc5a0b448))


## v0.87.0 (2026-09-24)

### Feature

* feat: STEP import scale/transform/rotate on either kernel (#389)

Co-authored-by: Claude Opus 5.5 (1M context) &lt;noreply@anthropic.com&gt; ([`a1fc214`](https://github.com/Krande/adapy/commit/a1fc214e63c3906e3a5803c453774e2e1189954c))


## v0.86.2 (2026-09-24)

### Fix

* fix(cad): kernel parity in CI — construction verbs without xfails, both kernels in one env, adacpp by default (#385)

Co-authored-by: oleandor &lt;oleandor@gmail.com&gt;
Co-authored-by: Claude Fable 5.1 &lt;noreply@anthropic.com&gt; ([`4335b5e`](https://github.com/Krande/adapy/commit/4335b5ee0438042969f26b9ada5f76fbb2152f4d))


## v0.86.1 (2026-09-24)

### Fix

* fix(ci): test the conda package the way conda-forge does; gates read the installed package (#390)

Co-authored-by: Claude Opus 5.5 (1M context) &lt;noreply@anthropic.com&gt; ([`dcdacb1`](https://github.com/Krande/adapy/commit/dcdacb1c2579bf313c9d633283d8bf6a1d584dda))


## v0.86.0 (2026-09-23)

### Feature

* feat(fem): report what a conversion could not carry across (#388)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt;
Co-authored-by: Kristoffer Andersen &lt;kristoffer_andersen@outlook.com&gt; ([`9edf48a`](https://github.com/Krande/adapy/commit/9edf48a5a406a673bf243243ab89f01ef11488a0))


## v0.85.0 (2026-09-23)

### Feature

* feat: Scene &gt; Clashes tab — identify, type and group a model&#39;s joints (#384)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`ba99196`](https://github.com/Krande/adapy/commit/ba991962bb291b86df734446dc5c52c9ef183b82))


## v0.84.3 (2026-09-23)

### Fix

* fix: per-worker result pipes so a killed pool worker can&#39;t wedge the rest (#387)

Co-authored-by: Claude Opus 5.5 (1M context) &lt;noreply@anthropic.com&gt; ([`a2492c5`](https://github.com/Krande/adapy/commit/a2492c5fbec81eb23c07bf5f6d3b5fa8cde26748))


## v0.84.2 (2026-09-23)

### Fix

* fix(abaqus): stop a section-name capture from swallowing the rest of the deck (#383)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt;
Co-authored-by: Kristoffer Andersen &lt;kristoffer_andersen@outlook.com&gt; ([`7fec628`](https://github.com/Krande/adapy/commit/7fec6280f134e45a92b83dcefe07e9186c0dfa41))


## v0.84.1 (2026-09-23)

### Fix

* fix(cad): stop de-duplicating adacpp edges on a placement-blind identity (#382)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`b9a3b42`](https://github.com/Krande/adapy/commit/b9a3b42678da3fb13ae4a75505b1b95e11c15d58))


## v0.84.0 (2026-09-23)

### Feature

* feat: asset publish/unpublish surface, change feed and the IFC sweep (#380)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`19ffc9a`](https://github.com/Krande/adapy/commit/19ffc9ae13b22230f8eef598f2a4e2363297a2ca))


## v0.83.0 (2026-09-22)

### Feature

* feat(cli): ada convert reaches every format adapy can write (#379)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt;
Co-authored-by: Kristoffer Andersen &lt;kristoffer_andersen@outlook.com&gt; ([`987d5e5`](https://github.com/Krande/adapy/commit/987d5e5b0438c0d730168ca7e494a1ea424a77c9))


## v0.82.0 (2026-09-22)

### Feature

* feat: asset delivery kinds, on-demand builds and the core IFC provider (#378)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`3d295e6`](https://github.com/Krande/adapy/commit/3d295e60d06b9598cff36b72e46337a28d565637))


## v0.81.3 (2026-09-22)

### Fix

* fix(mesh): keep masses, eccentricities and hinges when a mesh is packed or merged (#376)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt;
Co-authored-by: Kristoffer Andersen &lt;kristoffer_andersen@outlook.com&gt; ([`c306466`](https://github.com/Krande/adapy/commit/c30646611d9ba13ea64581fa245d92954987384e))


## v0.81.2 (2026-09-22)

### Fix

* fix(fem): resolve an element surface to the face it names, not every node (#375)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt;
Co-authored-by: Kristoffer Andersen &lt;kristoffer_andersen@outlook.com&gt; ([`b752a72`](https://github.com/Krande/adapy/commit/b752a726115c5b7265701e2cb24d55c6dffc0b24))


## v0.81.1 (2026-09-22)

### Fix

* fix(fem): write a Sesam superelement Presel and Sestra accept (#374)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt;
Co-authored-by: Kristoffer Andersen &lt;kristoffer_andersen@outlook.com&gt; ([`02d7440`](https://github.com/Krande/adapy/commit/02d74400a309dc5ecc1ad886d762dbddc163887d))


## v0.81.0 (2026-09-22)

### Feature

* feat: asset browser tab shell and Assets tab on the published provider (#377)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`3f8084c`](https://github.com/Krande/adapy/commit/3f8084c7f8f81dad02dea1585e1e4d27a8de6875))


## v0.80.1 (2026-09-22)

### Fix

* fix(viewer): take the adacpp wasm base that ships adacpp_extrude, and fail the image build without it (#373)

Co-authored-by: Claude Fable 5.1 &lt;noreply@anthropic.com&gt;
Co-authored-by: krande &lt;kristoffer_andersen@outlook.com&gt; ([`4ebc87b`](https://github.com/Krande/adapy/commit/4ebc87b986788cd0f21f832dc0f5c0359cf43154))


## v0.80.0 (2026-09-22)

### Chore

* chore: move backend-agnostic modules out of ada.occ (#372)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`382ed72`](https://github.com/Krande/adapy/commit/382ed7276a1e1017f7e115750e004744ec186e6f))

### Feature

* feat(fem): beam solids on one shared extrusion core (supersedes #365, #368) (#370)

Co-authored-by: oleandor &lt;oleandor@gmail.com&gt;
Co-authored-by: Claude Fable 5.1 &lt;noreply@anthropic.com&gt; ([`115b2c0`](https://github.com/Krande/adapy/commit/115b2c0984b82a4f17f0de509d1bd1a4d7eda0a2))


## v0.79.0 (2026-09-21)

### Feature

* feat: core asset store — grammar, provider contract and browser routes (#371)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`0c7fca4`](https://github.com/Krande/adapy/commit/0c7fca43b2ec0865501e5c2d294d995344f3d898))


## v0.78.0 (2026-09-21)

### Feature

* feat: native IFC-&gt;GLB subset streaming via include_guids (#369)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`f2e3dac`](https://github.com/Krande/adapy/commit/f2e3dac5c6651bf2f2698cfb0454b5633aa79304))


## v0.77.0 (2026-09-21)

### Feature

* feat(fem): write beam end eccentricities as GECCEN, and a sections-and-offsets deck (#366)

Co-authored-by: Claude Fable 5.1 &lt;noreply@anthropic.com&gt;
Co-authored-by: Kristoffer Andersen &lt;kristoffer_andersen@outlook.com&gt; ([`02c24e4`](https://github.com/Krande/adapy/commit/02c24e40d2cdcf9249071efa9ec1f4ad25a28c65))


## v0.76.0 (2026-09-21)

### Feature

* feat(perf,api): Placement.is_identity without building a placement to compare against (#367)

Co-authored-by: Claude Fable 5.1 &lt;noreply@anthropic.com&gt; ([`2b1451a`](https://github.com/Krande/adapy/commit/2b1451a3d7165d86750b004a70ea9babc234e9d8))


## v0.75.2 (2026-09-18)

### Fix

* fix(worker): report elapsed time, not the wall clock, without a pool (#364)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`180a784`](https://github.com/Krande/adapy/commit/180a78479b0adbf3bbcd73447f00aae32588b3e4))


## v0.75.1 (2026-09-18)

### Fix

* fix(fem): give adapy one native node ordering, and permute per format (#362)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`c08feb3`](https://github.com/Krande/adapy/commit/c08feb3526708a8c806569d8db8949e470d7342b))


## v0.75.0 (2026-09-17)

### Feature

* feat: Buildable circular/tapered/torus solids, a generic external-model mirror seam, and a findable model list (#358)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`704d5b2`](https://github.com/Krande/adapy/commit/704d5b2cfe81c168f1337da7dddc533f996ec30a))


## v0.74.0 (2026-09-17)

### Feature

* feat(viewer): show FEM constraints in the Scene &gt; FEM tab (#361)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`2e80bb0`](https://github.com/Krande/adapy/commit/2e80bb01fb16635fec66cf49b3918701380d9536))


## v0.73.0 (2026-09-17)

### Feature

* feat(sesam): write shell-to-solid coupling as BLDEP (#360)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`664f241`](https://github.com/Krande/adapy/commit/664f24136c3d5b0e5558c6b3d6e4a33d165afd57))


## v0.72.0 (2026-09-17)

### Feature

* feat(sesam): make the writer linear in mesh size and stream to file (#359)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`15ec4d0`](https://github.com/Krande/adapy/commit/15ec4d083295e0eb153ae613c4270ebd981c90f0))


## v0.71.1 (2026-09-15)

### Fix

* fix(fem): read the line forces of beams RDPOINTS does not list (#357)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt;
Co-authored-by: Kristoffer Andersen &lt;kristoffer_andersen@outlook.com&gt; ([`1adcb20`](https://github.com/Krande/adapy/commit/1adcb20aa66d8115ee9b9dd633b15c4be625c5f5))


## v0.71.0 (2026-09-15)

### Chore

* chore(release): queue the release job instead of cancelling it (#356)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`8a5befc`](https://github.com/Krande/adapy/commit/8a5befc02db8755053bfbb6dec5d140e29585486))

### Feature

* feat(viewer,admin): a plugin can declare the file kinds it renders, and admin tables get resizable columns (#355)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`26cf5f3`](https://github.com/Krande/adapy/commit/26cf5f31caef58dd8f7c73a530bfe7a289e23e72))


## v0.70.5 (2026-09-13)

### Fix

* fix(fem,gxml): four audit-sweep defects, and springs become elements (#354)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`bdf8b3f`](https://github.com/Krande/adapy/commit/bdf8b3f3e3473fe61ca2b1ff236eb5ceeff55388))


## v0.70.4 (2026-09-13)

### Fix

* fix(geom): fuse a boundary arc a SAT loop split at a vertex that turns nothing (#353)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`b0090e9`](https://github.com/Krande/adapy/commit/b0090e9225c6830c41f825b221d202a22afeb1ab))


## v0.70.3 (2026-09-13)

### Fix

* fix: stop stored-model loads hanging on an unreachable object store, and fix the load metrics (#352)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`77d2fb7`](https://github.com/Krande/adapy/commit/77d2fb7b40b55b8731079871e7ee0475667b73be))


## v0.70.2 (2026-09-13)

### Fix

* fix(worker): retry a job-status report the API could not record (#351)

Co-authored-by: Claude Opus 5 &lt;noreply@anthropic.com&gt; ([`efd8332`](https://github.com/Krande/adapy/commit/efd8332334281a72df4479486cf5d110ed53c74b))


## v0.70.1 (2026-09-12)

### Fix

* fix: derive the worker&#39;s misroute exemptions from the format registry (#350)

Co-authored-by: Claude Fable 5.1 &lt;noreply@anthropic.com&gt; ([`899da06`](https://github.com/Krande/adapy/commit/899da0656f1f3431e560880907d34fd9f5061a3c))


## v0.70.0 (2026-09-12)

### Feature

* feat: job transport, a viewer runtime, websocket load, and the large files split into modules (#349)

Co-authored-by: Claude Fable 5.1 &lt;noreply@anthropic.com&gt; ([`607d4d6`](https://github.com/Krande/adapy/commit/607d4d60a2702d9afe106affc171727bf1a0d263))


## v0.69.0 (2026-09-11)

### Feature

* feat: a model session, the REST app on routers, and the first websocket save verb (#348)

Co-authored-by: oleandor &lt;oleandor@gmail.com&gt;
Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`b167e16`](https://github.com/Krande/adapy/commit/b167e16559b6047381e472a7e6812f0339956ce8))

* feat: websocket request correlation, REST route seams, and the folded viewer fixes (#347)

Lands websocket request correlation, the REST route/catalog seams, the frontend test gate, the scene-colour owner stack and the cellbuilder capability seam, and folds PRs #337, #342, #339, #341 and #340 with their review fixes.

Closes #337, closes #342, closes #339, closes #341, closes #340.

Co-authored-by: oleandor &lt;oleandor@gmail.com&gt;
Co-Authored-By: Claude Fable 5.1 &lt;noreply@anthropic.com&gt; ([`4f5c2ae`](https://github.com/Krande/adapy/commit/4f5c2ae26bf62a772fe086051c23d5db64d9ef8f))

* feat: Genie workspace (gnx) export, and in-process plugin listing without a queue (#345)

Folds #336 (list the plugins this process registered when there is no queue) and #343 (procedural model exports as a Genie workspace, gnx) into one release.

Co-authored-by: oleandor &lt;oleandor@gmail.com&gt;
Co-Authored-By: Claude Fable 5.1 &lt;noreply@anthropic.com&gt;
Claude-Session: https://claude.ai/code/session_01StVzo66kiCk6MGeAJGaMDL ([`190fe89`](https://github.com/Krande/adapy/commit/190fe898df2de67f744aac5a46133f45d069698b))


## v0.68.0 (2026-09-09)

### Feature

* feat(sesam): SIN result fields, load combinations, units, and viewer rendering (#326)

Co-authored-by: Claude Opus 5 &lt;noreply@anthropic.com&gt;
Co-authored-by: Kristoffer Andersen &lt;kristoffer_andersen@outlook.com&gt; ([`028790e`](https://github.com/Krande/adapy/commit/028790ef8fa3b8576b8ad248b1087fcab48053c2))


## v0.67.1 (2026-09-09)

### Fix

* fix(packaging): ship the REST migrations, and build the conda package in CI so a gap like that is visible (#335)

Co-authored-by: Claude Opus 5 &lt;noreply@anthropic.com&gt; ([`ef46490`](https://github.com/Krande/adapy/commit/ef46490a8e5e220c0944dd38f20ab3487005b23a))


## v0.67.0 (2026-09-09)

### Feature

* feat: source-node write route, plugin-job cron, admin job cancel, named CI bots (#330)

Co-authored-by: Claude Opus 5 &lt;noreply@anthropic.com&gt; ([`939c777`](https://github.com/Krande/adapy/commit/939c77769e6bce1fe7360473841e8c170272d6fb))


## v0.66.0 (2026-09-09)

### Feature

* feat(dexpi): DEXPI P&amp;ID in, routed 3D model out (#334)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`acce165`](https://github.com/Krande/adapy/commit/acce165b6abd843913490acff2b302519f90cae7))


## v0.65.0 (2026-09-09)

### Feature

* feat(viewer): a transport-neutral seam for the Stats panel, so local models populate it (#333)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`6b35c77`](https://github.com/Krande/adapy/commit/6b35c77ebfb88a0556d563c6ae6889cb877f3769))


## v0.64.2 (2026-09-09)

### Fix

* fix(rest): guard against jobs dispatching against an unfinished upload (#331) ([`6cdb41c`](https://github.com/Krande/adapy/commit/6cdb41ccc41c61737c58669af6b3c828cc1a98a2))


## v0.64.1 (2026-09-05)

### Fix

* fix(source-nodes): key rows by the scope prefix, not the dataclass repr (#329)

Co-authored-by: Claude Opus 5 &lt;noreply@anthropic.com&gt; ([`a923512`](https://github.com/Krande/adapy/commit/a9235128a85139695150084487c6925e564dce8a))


## v0.64.0 (2026-09-04)

### Feature

* feat(source-nodes): record when each node of an external source last changed (#328)

Co-authored-by: Claude Opus 5 &lt;noreply@anthropic.com&gt; ([`959a1a6`](https://github.com/Krande/adapy/commit/959a1a626f83620d5b4764ef0135668a067547c5))


## v0.63.0 (2026-09-04)

### Feature

* feat(external-models): let a provider expose more than one version of a model (#327)

Co-authored-by: Claude Opus 5 &lt;noreply@anthropic.com&gt; ([`4c3bb7e`](https://github.com/Krande/adapy/commit/4c3bb7eedcf3a3bfbd9e56cd30fcdc7e0e55f9b8))


## v0.62.5 (2026-09-03)

### Fix

* fix(occ): stop a degenerate boundary arc from deleting a curved plate (#324)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`c8df2cf`](https://github.com/Krande/adapy/commit/c8df2cf4d536cfacd423c2723e2588c23b81e433))


## v0.62.4 (2026-09-03)

### Fix

* fix(frontend): bound-collection display, timezone rendering, and a switch-user control (#323)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`fd5cab7`](https://github.com/Krande/adapy/commit/fd5cab7844c0a6b2c90d15ca39bd0d9ea0dbeccd))


## v0.62.3 (2026-09-03)

### Fix

* fix: a normal outcome should not look like a failure (#322)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`62eb64f`](https://github.com/Krande/adapy/commit/62eb64f66e225ac1552888c202ddf732dcbc0384))


## v0.62.2 (2026-09-03)

### Fix

* fix: Explain the issue-target token per forge (#321)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`26653c8`](https://github.com/Krande/adapy/commit/26653c891441589cbeba712284421bbc37c01955))


## v0.62.1 (2026-09-03)

### Fix

* fix(tests): skip the WASM host invariant outside a source checkout (#320)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`c7aa8f3`](https://github.com/Krande/adapy/commit/c7aa8f385855628e9fe03af05599602f25649598))


## v0.62.0 (2026-09-03)

### Feature

* feat(rest): preserve a failed job&#39;s input in an admin-only failure corpus (#319)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`319c977`](https://github.com/Krande/adapy/commit/319c977acc537aa4dda4bc610895e05b0bb29380))


## v0.61.6 (2026-09-03)

### Fix

* fix: a lost connection must not leave a process permanently broken (#318)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`06bf6cb`](https://github.com/Krande/adapy/commit/06bf6cb39664511b647818c7f92a4a9d0ef646b8))


## v0.61.5 (2026-09-03)

### Chore

* chore(deps): bump the dependencies group with 2 updates (#297)

Signed-off-by: dependabot[bot] &lt;support@github.com&gt;
Co-authored-by: dependabot[bot] &lt;49699333+dependabot[bot]@users.noreply.github.com&gt;
Co-authored-by: Kristoffer Andersen &lt;kristoffer_andersen@outlook.com&gt; ([`43a1915`](https://github.com/Krande/adapy/commit/43a1915bd0fd99f66b61ec229d820c33d471439e))

### Fix

* fix(cadit): unblock wasm ifc/mesh conversions and unnamed SAT faces (#317)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`7e6be3c`](https://github.com/Krande/adapy/commit/7e6be3c47b76c9ead1d8dcce6d6ec5f780e02b9d))


## v0.61.4 (2026-09-03)

### Fix

* fix(rest): actually cancel an in-process plugin job (#309)

Co-authored-by: Claude Opus 5 &lt;noreply@anthropic.com&gt;
Co-authored-by: Kristoffer Andersen &lt;kristoffer_andersen@outlook.com&gt; ([`144aa8d`](https://github.com/Krande/adapy/commit/144aa8d8398867608e52585f0ad8c908472f5585))


## v0.61.3 (2026-09-02)

### Fix

* fix(frontend): the Build line drops a release tag, showing only the version (#316)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`2f1091f`](https://github.com/Krande/adapy/commit/2f1091fda2541014c489660d2e79d59f24075c5e))


## v0.61.2 (2026-09-02)

### Chore

* chore(tests): assert the T-bar&#39;s segments and swept volume (#314)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`599c592`](https://github.com/Krande/adapy/commit/599c5923e9595dcd57c358254df53162d9e65b50))

### Fix

* fix(ci): build macOS natively on arm64 instead of under Rosetta (#315) ([`3b71617`](https://github.com/Krande/adapy/commit/3b71617f82ae4f724b6f47cd347bb40b5596d1b7))


## v0.61.1 (2026-09-02)

### Fix

* fix: two ways a Sesam deck fails the FEA bake outright (#306)

Co-authored-by: Claude Opus 5 &lt;noreply@anthropic.com&gt;
Co-authored-by: Kristoffer Andersen &lt;kristoffer_andersen@outlook.com&gt; ([`4ae6e49`](https://github.com/Krande/adapy/commit/4ae6e49bb223e11f282afa03abf909810dfa77e8))


## v0.61.0 (2026-09-02)

### Feature

* feat(api): let a plugin job require an admin, from two sources that only tighten (#313)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`79651a5`](https://github.com/Krande/adapy/commit/79651a5cfabd52fe2d903283bc8835b825884e85))


## v0.60.0 (2026-09-02)

### Feature

* feat: one Audit tab, fronted by an overview you can click into (#312)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`65ee4ba`](https://github.com/Krande/adapy/commit/65ee4bae1a89f1e2dd7e6ced43fb89cd901adc67))


## v0.59.0 (2026-09-01)

### Feature

* feat: an API-side env hook, so a deployment can authenticate its own API (#311)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`c87b106`](https://github.com/Krande/adapy/commit/c87b10611cd6d3ef3edc08be210ba157c880c408))


## v0.58.0 (2026-09-01)

### Feature

* feat(queue): let the worker registry live in its own KV bucket (#310)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`891470c`](https://github.com/Krande/adapy/commit/891470c934ddba20e4c33959cbf740c4348f8990))


## v0.57.0 (2026-08-31)

### Feature

* feat(worker): let a deployment disable a capability without a rebuild (#302)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`cfa3858`](https://github.com/Krande/adapy/commit/cfa3858ee672e81aff534e3313f3fa34b6f54f53))


## v0.56.0 (2026-08-31)

### Chore

* chore(worker-trust): a withheld capability must not look like an absent one (#304)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`8a42c59`](https://github.com/Krande/adapy/commit/8a42c59df366e185b4c4281c137ad5f81e4d1617))

### Feature

* feat(worker): advertise a capability only when fit to serve it (#305)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`2bc25cf`](https://github.com/Krande/adapy/commit/2bc25cfa7246b0bdba12d8885a6c7af40f8298e2))


## v0.55.0 (2026-08-31)

### Feature

* feat(external-models): providers that read as the signed-in user (#301) ([`971f78f`](https://github.com/Krande/adapy/commit/971f78f7e06f5183bc8ad51ff3388a52701d5363))


## v0.54.0 (2026-08-31)

### Feature

* feat(queue): make WebSocket and nkey auth actually reachable (#303)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`00ce40c`](https://github.com/Krande/adapy/commit/00ce40c397d0429ec4c9e7c69b445290dc513309))


## v0.53.0 (2026-08-31)

### Feature

* feat(plugins): let one plugin address several non-interchangeable pools (#300)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`d516bc7`](https://github.com/Krande/adapy/commit/d516bc7560ef5633a10ae8fe51f4ad333f9694cb))


## v0.52.1 (2026-08-31)

### Fix

* fix(worker): a plugin job must not die because `resource` is POSIX-only (#299)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`3038c55`](https://github.com/Krande/adapy/commit/3038c55c8bb44090490f72dd98b933f6bb20d79b))


## v0.52.0 (2026-08-31)

### Feature

* feat(queue): let a worker connect without the right to administer JetStream (#298)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`e6110c9`](https://github.com/Krande/adapy/commit/e6110c9cace6409dfa894f1e83724cc46d47f9e7))


## v0.51.2 (2026-08-30)

### Fix

* fix(queue): write the audit row before a worker can see the job (#296) ([`63c62bc`](https://github.com/Krande/adapy/commit/63c62bca7586b0b97872099b40f508b7034d4988))


## v0.51.1 (2026-08-30)

### Fix

* fix(restore-jobs): end the poll when the server no longer knows the job (#295) ([`be9fdaf`](https://github.com/Krande/adapy/commit/be9fdaf93aef6509cd569373458ffb5cb9db2873))


## v0.51.0 (2026-08-30)

### Feature

* feat(external-models): upload, declared by the provider and gzipped on the way (#294)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`5a65e07`](https://github.com/Krande/adapy/commit/5a65e07c8e28ecd7a23e78273ab669c6774837ca))


## v0.50.0 (2026-08-30)

### Chore

* chore: name things by what they do, not by who consumes them (#293)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`e1ab574`](https://github.com/Krande/adapy/commit/e1ab574c37593520cb61368f85fb45e8a9baeb5a))

### Feature

* feat(external-models): the panel, the binding, and the fixes found running it (#292)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`ee9248e`](https://github.com/Krande/adapy/commit/ee9248e922b1676e96871e8e319340b420248d68))


## v0.49.0 (2026-08-29)

### Feature

* feat: UI for the external-model API — scope binding and a model list (#288)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`56aac04`](https://github.com/Krande/adapy/commit/56aac0473489ea63fbb87fb4c388c8e08c4742f4))


## v0.48.0 (2026-08-28)

### Feature

* feat(plugins): external-model API with a built-in object-store provider (#287)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`daffa10`](https://github.com/Krande/adapy/commit/daffa10c69ba5fc62d50959a5d2fb4b9cde78534))


## v0.47.2 (2026-08-27)

### Chore

* chore(ci): gate the committed viewer bundle on where its strings came from (#285)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`a124d40`](https://github.com/Krande/adapy/commit/a124d4049fb75bb4294d3bf41583300a4486cc2e))

* chore: ignore claude (#284) ([`a69cff8`](https://github.com/Krande/adapy/commit/a69cff8791396b5beab21f37d307ca5ab9123b31))

### Fix

* fix: SIN pointer-table truncation, .SIN deep links, and an additive plugin API (1.1.0) (#286)

Co-authored-by: oleandor &lt;oleandor@gmail.com&gt;
Co-authored-by: Claude Opus 5 &lt;noreply@anthropic.com&gt; ([`b8e4774`](https://github.com/Krande/adapy/commit/b8e477421b6f516f5bba3532ab719e4bd6edc342))


## v0.47.1 (2026-08-27)

### Chore

* chore(ci): profile PRs without pull_request_target (#281) ([`7ee21d1`](https://github.com/Krande/adapy/commit/7ee21d18fcaccf2cf25969b0168193b042552fde))

* chore: bump deputy to v0.5.3 and trigger pr-review on labeled (#279) ([`256bb3f`](https://github.com/Krande/adapy/commit/256bb3fe45e29372e3b290651038f8dc9f062f13))

### Fix

* fix(plugins): repaint plugin panels when the theme changes (#283) ([`75b3bba`](https://github.com/Krande/adapy/commit/75b3bba4efb7b4f0590b86551c3364abe3d72437))

* fix(frontend): give dependency pre-bundling the same esnext target as the build (#282) ([`a01ecd7`](https://github.com/Krande/adapy/commit/a01ecd752e3e1e3c33236ee4ab98c4729caec0d3))


## v0.47.0 (2026-08-26)

### Feature

* feat: accept and manage published dataset blobs under assets/ (#278) ([`68eb3c1`](https://github.com/Krande/adapy/commit/68eb3c1605599e4faba9ca88d4592467f6d35a02))


## v0.46.2 (2026-08-26)

### Fix

* fix: resolve a part&#39;s absolute placement once, not once per element (#277)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`5f5964d`](https://github.com/Krande/adapy/commit/5f5964d51bbba623212bffef064dcf271da9d926))


## v0.46.1 (2026-08-26)

### Chore

* chore: document the `ada` CLI and pin it against drift (#275)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`f10c924`](https://github.com/Krande/adapy/commit/f10c924eac109798e22e7b960cf9c601be2d68ee))


## v0.46.0 (2026-08-26)

### Feature

* feat: put the CAD backends under a parity gate and bridge handles into pythonocc (#274)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`1cd1303`](https://github.com/Krande/adapy/commit/1cd1303843b4ecc0352443b748ef44f3e349e21a))


## v0.45.8 (2026-08-26)

### Chore

* chore(ci): bump deputy to v0.5.2 and drop the inline gitpython pin (#273)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`7e391bf`](https://github.com/Krande/adapy/commit/7e391bf7cbc52766c6a479d8870a06a0677b8f01))

### Fix

* fix(viewer): stand spec-conformant Y-up glTF upright in the Z-up scene (#276)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`7a557b6`](https://github.com/Krande/adapy/commit/7a557b69d2cbe8e0ceb56ccd5ce8352efa0c10b4))


## v0.45.7 (2026-08-25)

### Fix

* fix(occ): name OCCT&#39;s own alerts when a BOPAlgo run fails (#272)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`3bd743a`](https://github.com/Krande/adapy/commit/3bd743a5c20e1384f9f02765a3c293e0d64e9018))


## v0.45.6 (2026-08-25)

### Fix

* fix: selecting a spatial container names it and describes it (#271)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`c573ee4`](https://github.com/Krande/adapy/commit/c573ee49302fdcb42185d1fc5600ae39c812de4c))


## v0.45.5 (2026-08-25)

### Fix

* fix: close leaked mkstemp fds and gate tests/comms/rest on pull requests (#270) ([`25269fb`](https://github.com/Krande/adapy/commit/25269fb978b14e6621478a44bb0203438790ac38))


## v0.45.4 (2026-08-25)

### Fix

* fix: give a procedural compile log its own run identity (#269)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`88ba77a`](https://github.com/Krande/adapy/commit/88ba77a48295ad5bc1b454cb03cd2626dcf636f1))


## v0.45.3 (2026-08-25)

### Fix

* fix(rest): stop doc normalizers deleting keys they do not declare (#268)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`f1f2624`](https://github.com/Krande/adapy/commit/f1f26243cf5fb09158d7641fd9a001988d31a136))


## v0.45.2 (2026-08-25)

### Fix

* fix(rest): keep blueprint_name through doc normalization (#267)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`7fcaad8`](https://github.com/Krande/adapy/commit/7fcaad8f70b1427b45545f37d109e45a01c86c6c))


## v0.45.1 (2026-08-25)

### Chore

* chore(frontend): clear the open npm security advisories in the lockfile (#265)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`5ceafc4`](https://github.com/Krande/adapy/commit/5ceafc46722261840cb1800f5217938c3100efe7))

### Fix

* fix(cad): make shape-distance queries work on the default backend (#266)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`3f6564d`](https://github.com/Krande/adapy/commit/3f6564d258c03c83dd2d9f12c06389c772aa42a5))


## v0.45.0 (2026-08-24)

### Feature

* feat(visit): carry stable node identity through the scene hierarchy (#264)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`5305ea0`](https://github.com/Krande/adapy/commit/5305ea002884ba58c09be413b4dab4f2eae5c37c))


## v0.44.1 (2026-08-24)

### Fix

* fix(cad): guard the native merge_cells against a single operand (#263)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`b3aa5af`](https://github.com/Krande/adapy/commit/b3aa5afce6b13ab0ca46cc97ab4527a5a743d3b0))


## v0.44.0 (2026-08-24)

### Feature

* feat(viewer): let a deployment pick the default UI shell at runtime (#262)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`80ea7dc`](https://github.com/Krande/adapy/commit/80ea7dc1e36aaf4e5cabf58184889d31ca4b37ab))


## v0.43.1 (2026-08-24)

### Fix

* fix(plugins): make the plugin overlay reach the CSS pipeline (#261)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`1749219`](https://github.com/Krande/adapy/commit/174921976c337aebfb86fddb61115a23ed190654))


## v0.43.0 (2026-08-23)

### Feature

* feat(viewer-api): add a publicly-readable settings namespace for plugin config (#260) ([`b128aa2`](https://github.com/Krande/adapy/commit/b128aa26b37c03ce36cdeccf1ec7a4ae63650416))


## v0.42.1 (2026-08-23)

### Fix

* fix(viewer): reach is_offerable without importing ada.topo_model (#259)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`b0b01c9`](https://github.com/Krande/adapy/commit/b0b01c96cf5f3352f3d83cfc65032d5e3d6e2fb0))


## v0.42.0 (2026-08-23)

### Feature

* feat(viewer): acquire access tokens for other resources in the OIDC client (#258)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`9f2a6e4`](https://github.com/Krande/adapy/commit/9f2a6e4f026d8c9ee2eb857810c5e98618bc4581))


## v0.41.0 (2026-08-22)

### Feature

* feat(engines): let a worker advertise a procedural engine it has installed (#257)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`b38babc`](https://github.com/Krande/adapy/commit/b38babc1b03f59c20e3e359c67fd90172e472698))


## v0.40.0 (2026-08-22)

### Feature

* feat: UI-shell plugin system and the @/viewer-core contract (#256)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`f6c4529`](https://github.com/Krande/adapy/commit/f6c4529036efe9b3fe75452e759f215160786c8e))


## v0.39.0 (2026-08-22)

### Chore

* chore: migrate CI to deputy and publish to PyPI directly (#255)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`d8f6912`](https://github.com/Krande/adapy/commit/d8f6912398171f263daa12a0c1cddc20e295b371))

### Feature

* feat(worker): consume every advertised capability pool, not just the first (#254)

Co-authored-by: Claude Opus 5 (1M context) &lt;noreply@anthropic.com&gt; ([`4cff3f3`](https://github.com/Krande/adapy/commit/4cff3f37c803c35c9bd13f445eb25bfb6440a13c))


## v0.38.0 (2026-08-22)

### Feature

* feat: add an admin plugin region and a plugin model-load handle (#253) ([`d864467`](https://github.com/Krande/adapy/commit/d864467cfc01d3e01ead6cbc33f556305eb51ed7))


## v0.37.0 (2026-08-17)

### Feature

* feat: viewer plugin-system scaffolding (extension-point framework) (#250)

Signed-off-by: dependabot[bot] &lt;support@github.com&gt;
Co-authored-by: Claude Opus 4.8 &lt;noreply@anthropic.com&gt;
Co-authored-by: dependabot[bot] &lt;49699333+dependabot[bot]@users.noreply.github.com&gt; ([`94c3536`](https://github.com/Krande/adapy/commit/94c353686a710069a85f3e4adfd869d601cdc93c))


## v0.36.0 (2026-08-16)

### Feature

* feat: Sesam SIN/SIF reader and writer enrichments (#251)

Co-authored-by: Claude Opus 4.8 &lt;noreply@anthropic.com&gt; ([`bbee7b4`](https://github.com/Krande/adapy/commit/bbee7b4a552305a8d441448df1f921bdd03182fe))


## v0.35.1 (2026-08-15)

### Fix

* fix: pin trimesh 5.x and declare openpyxl as an explicit dependency (#249)

Co-authored-by: Claude Opus 4.8 &lt;noreply@anthropic.com&gt; ([`187dbd7`](https://github.com/Krande/adapy/commit/187dbd79f36639cd77856b913cedb4d1fa8eb13a))


## v0.35.0 (2026-08-14)

### Feature

* feat: procedural cell-modelling engine + viewer cellbuilder (#248)

Co-authored-by: Claude Fable 5 &lt;noreply@anthropic.com&gt; ([`4fe5e8a`](https://github.com/Krande/adapy/commit/4fe5e8ab3ab2d00722d432c2ff17fe3a0cfcb5d2))


## v0.34.1 (2026-07-26)

### Fix

* fix: weld thick curved-shell cap-wall seams watertight (#246)

Co-authored-by: Claude Opus 4.8 (1M context) &lt;noreply@anthropic.com&gt; ([`e85a9ca`](https://github.com/Krande/adapy/commit/e85a9ca8444c2cc1c9e7fae2dab99ce76f71a9a8))


## v0.34.0 (2026-07-20)

### Feature

* feat: analytic FEM→CAD export across step/ifc/xml with native-first geometry and produced-file parity (#245)

Co-authored-by: Claude Opus 4.8 (1M context) &lt;noreply@anthropic.com&gt; ([`37db6ed`](https://github.com/Krande/adapy/commit/37db6edcb0a22cd4452bca36bbba6689ea78d37b))


## v0.33.0 (2026-07-18)

### Feature

* feat: worker detail modal in the admin Workers tab (#244)

Co-authored-by: Claude Opus 4.8 (1M context) &lt;noreply@anthropic.com&gt; ([`497c226`](https://github.com/Krande/adapy/commit/497c22691d999456a67c7540d189f192f6fc030f))


## v0.32.1 (2026-07-17)

### Fix

* fix: bump adacpp pins to 0.16.1 (#243)

Co-authored-by: Claude Opus 4.8 (1M context) &lt;noreply@anthropic.com&gt; ([`dbf05f3`](https://github.com/Krande/adapy/commit/dbf05f385ed68c7c7692f8cf7e0e6826e0552eec))


## v0.32.0 (2026-07-17)

### Chore

* chore: skip the tess-env source lint when there is no source tree (#241)

Co-authored-by: Claude Opus 4.8 (1M context) &lt;noreply@anthropic.com&gt; ([`a3d0066`](https://github.com/Krande/adapy/commit/a3d0066b3d160c365210cedf799da957df6c5e74))

### Feature

* feat: neutral B-rep connectivity store for lossless GeniE concept-XML roundtrips (#242)

Co-authored-by: Claude Opus 4.8 (1M context) &lt;noreply@anthropic.com&gt; ([`8813841`](https://github.com/Krande/adapy/commit/8813841b15819ea6628c5500bf27d490a7e955c7))


## v0.31.0 (2026-07-15)

### Feature

* feat: Emit real ACIS SAT in the Genie XML writer so Genie stops rebuilding it on import (#238) ([`53b7e63`](https://github.com/Krande/adapy/commit/53b7e63ef3e25cb9e7e608d7b3ea60ed03e169e1))


## v0.30.1 (2026-07-15)

### Fix

* fix: drop the empty env block that invalidated publish-image (#240)

Co-authored-by: Claude Opus 4.8 (1M context) &lt;noreply@anthropic.com&gt; ([`a427771`](https://github.com/Krande/adapy/commit/a427771ea1f516ff5b3a03509adc4b0c47a16b15))


## v0.30.0 (2026-07-15)

### Feature

* feat: discover tessellation tracks from adacpp and publish them to the API (#239)

Co-authored-by: Claude Opus 4.8 (1M context) &lt;noreply@anthropic.com&gt; ([`90e03a0`](https://github.com/Krande/adapy/commit/90e03a0d11c1fd4b58ce9b925df988031def2904))


## v0.29.0 (2026-07-14)

### Feature

* feat: lazy shape store, native IFC pipeline, in-browser conversion, viewer mesh tools (#235)

Co-authored-by: Claude Fable 5 &lt;noreply@anthropic.com&gt; ([`ec25512`](https://github.com/Krande/adapy/commit/ec2551246bf89e17e47270fce56eb23ef384665b))

### Fix

* fix(chart): heartbeat livenessProbe opt-in — stop crashlooping capability workers

The pull-loop heartbeat livenessProbe (task #74) was emitted for EVERY worker
pool, but only the adapy worker image writes /tmp/worker-alive. The abaqus and
weld-gen capability pools run foreign images (adapy-viewer-worker-abaqus, an old
base; asa-weld-gen-runner) that never write it, so the probe failed every cycle
and SIGKILL-crashlooped them (exit 137 ~4.5min after start) — which in turn spammed
PodCrashLooping/PodCrashLoopingSlow alerts all night.

Make the heartbeat probe opt-in: the helper emits it only when a pool sets
`heartbeatLiveness: true` (now the default on the adapy `worker` pool) or supplies
its own `livenessProbe:`. Capability pools that do neither get no liveness probe.
helm template verified: main worker keeps the heartbeat probe, abaqus + weld-gen
render with none.

Co-Authored-By: Claude Opus 4.8 (1M context) &lt;noreply@anthropic.com&gt; ([`b606c1d`](https://github.com/Krande/adapy/commit/b606c1d7cbf7175f159eb9f2217d6f6615a8e211))

### Unknown

* chart: worker livenessProbe on the pull-loop heartbeat file [nodocs]

Restart a worker whose JetStream pull loop has stalled (durable consumer wedged
after a NATS restart — pod Running but num_waiting=0, jobs unconsumed) instead of
leaving it silently broken. Exec probe checks /tmp/worker-alive (touched every
pull round / conversion progress by the worker) is &lt;120s fresh; 120s init +
4x30s failure grace tolerates long conversions and cold NATS starts. Overridable
via .worker.livenessProbe.

Co-Authored-By: Claude Opus 4.8 (1M context) &lt;noreply@anthropic.com&gt; ([`7b3108e`](https://github.com/Krande/adapy/commit/7b3108e5147f07ebafb2ef2ba1c7eab8cc32bbeb))


## v0.28.0 (2026-07-03)

### Feature

* feat: native geometry coverage, FEM-CAD merge, and cross-format parity fixes (#234)

Co-authored-by: Claude Opus 4.8 &lt;noreply@anthropic.com&gt; ([`d488379`](https://github.com/Krande/adapy/commit/d4883799d4e965b81dcdc29abfae049fa8fe0afd))


## v0.27.0 (2026-06-30)

### Feature

* feat: native no-OCC STEP/IFC conversion pipeline wired into the viewer worker (#232)

Co-authored-by: Claude Opus 4.8 &lt;noreply@anthropic.com&gt; ([`3bc633c`](https://github.com/Krande/adapy/commit/3bc633ca8149d1d9fdb172d662d90fff78e8d986))


## v0.26.0 (2026-06-25)

### Feature

* feat: OCC-free libtess2 CAD→GLB tessellation pipeline + audit tooling (#230)

Co-authored-by: Claude Opus 4.8 &lt;noreply@anthropic.com&gt; ([`956e8b0`](https://github.com/Krande/adapy/commit/956e8b0a676de9c8e145447ac72b28db2b00290b))


## v0.25.0 (2026-06-20)

### Feature

* feat: streaming conversion + FEA bake, leaner concept objects, audit-panel and curved-plate/SAT fixes (#228)

Co-authored-by: Claude Opus 4.8 &lt;noreply@anthropic.com&gt; ([`a3b50e7`](https://github.com/Krande/adapy/commit/a3b50e70361de42a31bffad960f3bb35eb5153cb))


## v0.24.0 (2026-06-18)

### Feature

* feat: memory-bounded streaming IFC writer for large FEM to IFC (#227)

Co-authored-by: Claude Opus 4.8 &lt;noreply@anthropic.com&gt; ([`124a50e`](https://github.com/Krande/adapy/commit/124a50e132f23d3ad1289a89ef118c616c5cc5e0))


## v0.23.1 (2026-06-18)

### Fix

* fix: write swept welds to IFC without p1/p2 (#226)

Co-authored-by: Claude Opus 4.8 (1M context) &lt;noreply@anthropic.com&gt; ([`71850c2`](https://github.com/Krande/adapy/commit/71850c283f48edfa15ccaefa951b88712693820f))


## v0.23.0 (2026-06-17)

### Feature

* feat: in-browser WASM conversion engine with full worker-matrix parity (#225)

Co-authored-by: Claude Opus 4.8 (1M context) &lt;noreply@anthropic.com&gt; ([`ef540ff`](https://github.com/Krande/adapy/commit/ef540ff79ab3448434b03f6f030f11f0dcd36bf5))


## v0.22.0 (2026-06-14)

### Feature

* feat: round-trip all Part primitives to/from IFC (#16) (#224)

Co-authored-by: Claude Opus 4.8 (1M context) &lt;noreply@anthropic.com&gt; ([`112a865`](https://github.com/Krande/adapy/commit/112a86527a9e0b41369abd0e1569f7a2778be47c))


## v0.21.0 (2026-06-14)

### Feature

* feat: IFC geometry-primitive coverage (#47) — Tiers 1–3 (#223)

Co-authored-by: Claude Opus 4.8 (1M context) &lt;noreply@anthropic.com&gt; ([`f9990e4`](https://github.com/Krande/adapy/commit/f9990e4264ebe3d8e8c38aa002783e593c43c4d4))


## v0.20.2 (2026-06-14)

### Fix

* fix: edge-overlay highlight on high-index objects (highp int) + cross-buffer guard (#222)

Co-authored-by: Claude Opus 4.8 (1M context) &lt;noreply@anthropic.com&gt; ([`5a547bc`](https://github.com/Krande/adapy/commit/5a547bca2a5ca22bc8e6ca6b5ebe7b709b459058))


## v0.20.1 (2026-06-12)

### Fix

* fix: touching is not overlapping in is_face_inside_box (#221)

Co-authored-by: Claude Fable 5 &lt;noreply@anthropic.com&gt; ([`7e9f5cf`](https://github.com/Krande/adapy/commit/7e9f5cf7363432c41b4944dd95b87af1574e78eb))


## v0.20.0 (2026-06-11)

### Feature

* feat: storage panel revamp with user file management and viewer UX fixes (#220)

Co-authored-by: Claude Fable 5 &lt;noreply@anthropic.com&gt; ([`72d9a3d`](https://github.com/Krande/adapy/commit/72d9a3d231af48846bba12b84b5b7029a7ec4df4))


## v0.19.0 (2026-06-11)

### Feature

* feat: per-worker memory caps and crash-proof job consumption (#219)

Co-authored-by: Claude Opus 4.8 &lt;noreply@anthropic.com&gt; ([`a1839cc`](https://github.com/Krande/adapy/commit/a1839cc1c0c8c78db61ff67414544c414b545fd5))


## v0.18.4 (2026-06-11)

### Fix

* fix: arc-sense face rebuilds and id-keyed viewer selection (#218)

Co-authored-by: Claude Opus 4.8 &lt;noreply@anthropic.com&gt; ([`ccab2d8`](https://github.com/Krande/adapy/commit/ccab2d81c6a0aa5cb37b997e77308a3be7949f7c))


## v0.18.3 (2026-06-10)

### Fix

* fix: bound runaway faces in streaming STEP tessellation (#217)

Co-authored-by: Claude Opus 4.8 &lt;noreply@anthropic.com&gt; ([`3028d45`](https://github.com/Krande/adapy/commit/3028d45861f8bd566f6e29328b626b01e13c5237))


## v0.18.2 (2026-06-10)

### Fix

* fix: derive loft-face normal from wire geometry when face_plane is None (#216)

Co-authored-by: Claude Opus 4.8 &lt;noreply@anthropic.com&gt; ([`beb4339`](https://github.com/Krande/adapy/commit/beb4339c4cb535b1a368f3f34f0ce2e9305c13df))


## v0.18.1 (2026-06-10)

### Fix

* fix: bound memory of streaming STEP-&gt;GLB conversion (#214)

Co-authored-by: Claude Opus 4.8 (1M context) &lt;noreply@anthropic.com&gt; ([`a1684d8`](https://github.com/Krande/adapy/commit/a1684d870c7b18fb2b451561827a7bbd04ff7c8b))


## v0.18.0 (2026-06-09)

### Feature

* feat: apply STEP assembly-instance transforms in the streaming reader (#213)

Co-authored-by: Claude Opus 4.8 (1M context) &lt;noreply@anthropic.com&gt; ([`7165e64`](https://github.com/Krande/adapy/commit/7165e6442cfbd4ed8c8ab7314cad559ad54e59f0))


## v0.17.3 (2026-06-09)

### Fix

* fix: orphaned last-deployed SHA must not brick the detect job (#212)

Co-authored-by: Claude Opus 4.8 (1M context) &lt;noreply@anthropic.com&gt; ([`d78b30a`](https://github.com/Krande/adapy/commit/d78b30a6c03c007c11a8fb95c8d2768149bca186))


## v0.17.2 (2026-06-09)

### Fix

* fix: per-solid tessellation timeout so one hung solid cannot freeze the STEP conversion (#211)

Co-authored-by: Claude Opus 4.8 (1M context) &lt;noreply@anthropic.com&gt; ([`f7e04da`](https://github.com/Krande/adapy/commit/f7e04da2e4ccda6b61e36f7e9239fbf4ff2e1a88))


## v0.17.1 (2026-06-09)

### Fix

* fix: reserve a CPU for the STEP tessellation pool to stop the redelivery cascade (#210)

Co-authored-by: Claude Opus 4.8 (1M context) &lt;noreply@anthropic.com&gt; ([`df58505`](https://github.com/Krande/adapy/commit/df58505ee4db608c8ac2ddab3b91e52a05c06cd6))


## v0.17.0 (2026-06-09)

### Feature

* feat: kernel-free streaming STEP reader and memory-bounded STEP to GLB conversion (#209)

Co-authored-by: Claude Opus 4.8 (1M context) &lt;noreply@anthropic.com&gt; ([`1f219f1`](https://github.com/Krande/adapy/commit/1f219f1237699313ec1957a13df491c7b2d7bde1))


## v0.16.0 (2026-06-08)

### Feature

* feat: FEM streaming-viewer unification, robust non-destructive multipart merge, and adacpp 0.6.0 (#207)

Co-authored-by: Claude Opus 4.8 (1M context) &lt;noreply@anthropic.com&gt; ([`399a943`](https://github.com/Krande/adapy/commit/399a9432f0742077508e633c6ad6c3ba8f9172d6))


## v0.15.0 (2026-06-06)

### Feature

* feat: array-backed FEM mesh substrate with lazy node/elem proxies (#204)

Co-authored-by: Claude Opus 4.8 &lt;noreply@anthropic.com&gt; ([`7d18cc4`](https://github.com/Krande/adapy/commit/7d18cc42d34fc06d2bd58a90dce21dde3c39a454))


## v0.14.0 (2026-06-06)

### Feature

* feat: fast FEM-shell plate path, FEM-&gt;STEP streaming, merged-plate guard (#203)

Co-authored-by: Claude Opus 4.8 &lt;noreply@anthropic.com&gt; ([`e193126`](https://github.com/Krande/adapy/commit/e193126c4d86fd48c06b85c3d1e3b3c278762b97))


## v0.13.0 (2026-06-05)

### Feature

* feat: streaming AP242 STEP writer to avoid FEM-to-STEP worker OOM (#202)

Co-authored-by: Claude Opus 4.8 &lt;noreply@anthropic.com&gt; ([`a8933df`](https://github.com/Krande/adapy/commit/a8933df9818b532f9505931c149deef9c0239601))


## v0.12.0 (2026-06-05)

### Chore

* chore: drop oversized analysis notebooks from docs, fix gh-pages publish (#200)

Co-authored-by: Claude Opus 4.8 (1M context) &lt;noreply@anthropic.com&gt; ([`7c98d48`](https://github.com/Krande/adapy/commit/7c98d48adb4d5811e8932d8734524ce8bfa2dbf2))

### Feature

* feat: cross-section + curved-plate + sphere round-trip; valid IFC (#201)

Co-authored-by: Claude Opus 4.8 (1M context) &lt;noreply@anthropic.com&gt; ([`09efdd6`](https://github.com/Krande/adapy/commit/09efdd64f7a957f854d22334ba3ba8a95ba10b6a))


## v0.11.0 (2026-06-05)

### Feature

* feat: FEM→CAD export: O(N) performance, ~2× smaller/faster STEP, fem-to-objects + surface reconstruction, viewer/convert fixes (#199)

Co-authored-by: Claude Opus 4.8 (1M context) &lt;noreply@anthropic.com&gt; ([`12ec05c`](https://github.com/Krande/adapy/commit/12ec05cb9b9fd2bd5f43f3fde004b241dff04e14))


## v0.10.0 (2026-06-04)

### Chore

* chore: FEA-docs effective-mass comparison tables + publish Pages on docs changes (#195)

Co-authored-by: Claude Opus 4.8 (1M context) &lt;noreply@anthropic.com&gt; ([`301bf0b`](https://github.com/Krande/adapy/commit/301bf0bf6215c218b5bc19fcee3f445beb13fa82))

### Feature

* feat: Fem mesher fixes and topology graph stable identify feature (#198)

Co-authored-by: Claude Opus 4.8 &lt;noreply@anthropic.com&gt; ([`a964110`](https://github.com/Krande/adapy/commit/a964110c8329700cd8b57c7fe946f416f02bb5d3))

* feat: fast image builds for viewer/worker/docs (#197)

Co-authored-by: Claude Opus 4.8 (1M context) &lt;noreply@anthropic.com&gt; ([`07c51e4`](https://github.com/Krande/adapy/commit/07c51e447e0d3629c4f40efc3d8d7490bdc6f48d))


## v0.9.0 (2026-06-03)

### Chore

* chore: consume adacpp-published wasm base; drop local OCCT compile + FEA CI (#192)

Co-authored-by: Claude Opus 4.8 (1M context) &lt;noreply@anthropic.com&gt; ([`da7aebb`](https://github.com/Krande/adapy/commit/da7aebb631fcdd5414c8af646307ed0fe7020eba))

* chore: bump the dependencies group across 1 directory with 6 updates (#191)

Signed-off-by: dependabot[bot] &lt;support@github.com&gt;
Co-authored-by: dependabot[bot] &lt;49699333+dependabot[bot]@users.noreply.github.com&gt;
Co-authored-by: Kristoffer Andersen &lt;kristoffer_andersen@outlook.com&gt; ([`f9b5c62`](https://github.com/Krande/adapy/commit/f9b5c62ede529a1fbeaef8fdc34bbf098102b2c4))

### Feature

* feat: FEM 2nd-order element topology, Calculix FRD element-drop fix + effective modal mass (#193)

Co-authored-by: Claude Opus 4.8 (1M context) &lt;noreply@anthropic.com&gt; ([`3eec771`](https://github.com/Krande/adapy/commit/3eec7711d02a1871798c1f0e0d91f03006c3bd79))


## v0.8.0 (2026-06-03)

### Feature

* feat: v0.8 — Backend abstraction, topology, and viewer overhaul (#190)

Co-authored-by: Claude Opus 4.7 &lt;noreply@anthropic.com&gt; ([`2b5cfa3`](https://github.com/Krande/adapy/commit/2b5cfa38b2e1f09f969adb57a86a10340c2be460))


## v0.7.12 (2026-04-15)

### Chore

* chore: bump the dependencies group across 1 directory with 2 updates (#183)

Signed-off-by: dependabot[bot] &lt;support@github.com&gt;
Co-authored-by: dependabot[bot] &lt;49699333+dependabot[bot]@users.noreply.github.com&gt; ([`8e8260f`](https://github.com/Krande/adapy/commit/8e8260f097df8893d60cce961be988ac7a000aed))

* chore: bump the dependencies group with 5 updates (#177)

Signed-off-by: dependabot[bot] &lt;support@github.com&gt;
Co-authored-by: dependabot[bot] &lt;49699333+dependabot[bot]@users.noreply.github.com&gt; ([`b3727c8`](https://github.com/Krande/adapy/commit/b3727c8e762c21d93b3154f68365d15a06611cd1))

* chore: configure git user for commits in GitHub Actions (#176) ([`44e4ef3`](https://github.com/Krande/adapy/commit/44e4ef34f7ea12e39f8c3a9711aae5c807520190))

* chore: add profiling scripts, CI workflow, and benchmark configuration (#175) ([`30ee010`](https://github.com/Krande/adapy/commit/30ee01042961502025a968873d99697cc8d34aec))

### Fix

* fix: gxml import issues for some plates with internal edge or point in plate surface  (#185)

Co-authored-by: krande &lt;kristoffer_andersen@outlook.com&gt; ([`5b90a20`](https://github.com/Krande/adapy/commit/5b90a2015743a4e2c8f9774b9d43614a21be0d3b))

* fix: justification fix, beam offset calc fixes, ifc and glb export fixes and more (#182)

Co-authored-by: Kristoffer Andersen &lt;kristoffer_andersen@outlook.com&gt; ([`caaf186`](https://github.com/Krande/adapy/commit/caaf1863a7b4dd71f72f37f3772ff48980628692))


## v0.7.11 (2026-01-28)

### Chore

* chore: bump actions/upload-artifact from 5 to 6 in the dependencies group (#172)

Signed-off-by: dependabot[bot] &lt;support@github.com&gt;
Co-authored-by: dependabot[bot] &lt;49699333+dependabot[bot]@users.noreply.github.com&gt; ([`9bc4058`](https://github.com/Krande/adapy/commit/9bc40582bcbeb6ccfefbfe8e7f91d762c81d033c))

### Fix

* fix: cog calc (#174)

Co-authored-by: krande &lt;kristoffer_andersen@outlook.com&gt; ([`8ef0a67`](https://github.com/Krande/adapy/commit/8ef0a67058d64218a0b161e0e9eb9c3fb6640a89))


## v0.7.10 (2025-11-28)

### Chore

* chore: bump actions/checkout from 5 to 6 in the dependencies group (#170)

Signed-off-by: dependabot[bot] &lt;support@github.com&gt;
Co-authored-by: dependabot[bot] &lt;49699333+dependabot[bot]@users.noreply.github.com&gt; ([`03ca252`](https://github.com/Krande/adapy/commit/03ca25254d9cdf03943f6bfc497b6095d002dfce))

### Fix

* fix: websocket implementation (#171) ([`95770e5`](https://github.com/Krande/adapy/commit/95770e5a77bbfd55e38b99f3ddfbedc10c917ef0))


## v0.7.9 (2025-11-20)

### Chore

* chore: bump prefix-dev/setup-pixi from 0.9.2 to 0.9.3 in the dependencies group (#165)

Signed-off-by: dependabot[bot] &lt;support@github.com&gt;
Co-authored-by: dependabot[bot] &lt;49699333+dependabot[bot]@users.noreply.github.com&gt; ([`5565e8a`](https://github.com/Krande/adapy/commit/5565e8a26fe47c043ce11dff570875a4547404c0))

* chore: bump actions/upload-artifact from 4 to 5 in the dependencies group (#164)

Signed-off-by: dependabot[bot] &lt;support@github.com&gt;
Co-authored-by: dependabot[bot] &lt;49699333+dependabot[bot]@users.noreply.github.com&gt; ([`4274fd6`](https://github.com/Krande/adapy/commit/4274fd62c4f5ecc1c6c0aa40113fba98b41e65f1))

* chore: bump prefix-dev/setup-pixi from 0.9.1 to 0.9.2 in the dependencies group (#163)

Signed-off-by: dependabot[bot] &lt;support@github.com&gt;
Co-authored-by: dependabot[bot] &lt;49699333+dependabot[bot]@users.noreply.github.com&gt; ([`be3cdae`](https://github.com/Krande/adapy/commit/be3cdae035c39de4b39069936fda4f26e465a3b4))

* chore: bump github/codeql-action from 3 to 4 in the dependencies group (#162)

Signed-off-by: dependabot[bot] &lt;support@github.com&gt;
Co-authored-by: dependabot[bot] &lt;49699333+dependabot[bot]@users.noreply.github.com&gt; ([`50aae8d`](https://github.com/Krande/adapy/commit/50aae8d1a6ae5be9aa63562e7824a26a3317ac27))

* chore: bump prefix-dev/setup-pixi from 0.9.0 to 0.9.1 in the dependencies group (#161)

Signed-off-by: dependabot[bot] &lt;support@github.com&gt;
Co-authored-by: dependabot[bot] &lt;49699333+dependabot[bot]@users.noreply.github.com&gt; ([`18dbfee`](https://github.com/Krande/adapy/commit/18dbfeeb8f844046454b75de97bd33b2656c24c0))

### Fix

* fix: frontend copy &amp; fixes (#169) ([`a997ff0`](https://github.com/Krande/adapy/commit/a997ff01763085530cd94e0a2ff803cbd43a6b8f))


## v0.7.8 (2025-09-25)

### Fix

* fix: sections refactor and cleanup deprecated websocket handling (#160) ([`4c04b6b`](https://github.com/Krande/adapy/commit/4c04b6b523d105bfbbe169bf8d0d6142cdc88445))


## v0.7.7 (2025-09-19)

### Chore

* chore: bump CodSpeedHQ/action from 3 to 4 in the dependencies group (#157)

Signed-off-by: dependabot[bot] &lt;support@github.com&gt;
Co-authored-by: dependabot[bot] &lt;49699333+dependabot[bot]@users.noreply.github.com&gt;
Co-authored-by: Kristoffer Andersen &lt;kristoffer_andersen@outlook.com&gt; ([`134062b`](https://github.com/Krande/adapy/commit/134062b144295a1e4bb134b3069f50c7f971483c))

### Fix

* fix: minor sesam io fixes and various bugfixes  (#159) ([`9683d99`](https://github.com/Krande/adapy/commit/9683d99f3572c4ea236c6e2f07c8f935fd3f5914))


## v0.7.6 (2025-09-03)

### Chore

* chore: update curve calculations for NumPy 2.0 compatibility and adju… (#155) ([`c027383`](https://github.com/Krande/adapy/commit/c0273832245793488df50a3afbb08f7185f8d181))

### Fix

* fix: add embed_ada_extension param and conditional handling for ADA… (#156) ([`6b07cf6`](https://github.com/Krande/adapy/commit/6b07cf64f54c255c2509f8b2c457fd161a631bef))


## v0.7.5 (2025-09-01)

### Fix

* fix: sweep profile orientation (#154) ([`91b0e02`](https://github.com/Krande/adapy/commit/91b0e02888773db83ddbd0466e94551dc15d7e08))


## v0.7.4 (2025-08-19)

### Chore

* chore: bump the dependencies group with 2 updates (#153)

Signed-off-by: dependabot[bot] &lt;support@github.com&gt;
Co-authored-by: dependabot[bot] &lt;49699333+dependabot[bot]@users.noreply.github.com&gt; ([`e48d0ef`](https://github.com/Krande/adapy/commit/e48d0eff9d04c3bf90835c624d653236889349ea))

### Fix

* fix: fe points visualization and refactor (#151) ([`30299e4`](https://github.com/Krande/adapy/commit/30299e4c751c202845a405e448d01969510c3f7f))


## v0.7.3 (2025-08-11)

### Chore

* chore: bump prefix-dev/setup-pixi from 0.8.12 to 0.8.14 in the dependencies group (#149)

Signed-off-by: dependabot[bot] &lt;support@github.com&gt;
Co-authored-by: dependabot[bot] &lt;49699333+dependabot[bot]@users.noreply.github.com&gt; ([`e827517`](https://github.com/Krande/adapy/commit/e8275179c01b3ae4bb605b3877a3998e0cdde8b4))

* chore: bump prefix-dev/setup-pixi from 0.8.11 to 0.8.12 in the dependencies group (#148)

Signed-off-by: dependabot[bot] &lt;support@github.com&gt;
Co-authored-by: dependabot[bot] &lt;49699333+dependabot[bot]@users.noreply.github.com&gt; ([`7548db6`](https://github.com/Krande/adapy/commit/7548db65d318b64c1f1e7f0e7f042fc4d03d8b9a))

* chore: bump prefix-dev/setup-pixi from 0.8.10 to 0.8.11 in the dependencies group (#147)

Signed-off-by: dependabot[bot] &lt;support@github.com&gt;
Co-authored-by: dependabot[bot] &lt;49699333+dependabot[bot]@users.noreply.github.com&gt;
Co-authored-by: Kristoffer Andersen &lt;kristoffer_andersen@outlook.com&gt; ([`e3fe935`](https://github.com/Krande/adapy/commit/e3fe9357cf99d082e9e68dba75eadbd5038c802c))

### Fix

* fix: fe group mem (#150) ([`da8175c`](https://github.com/Krande/adapy/commit/da8175c5f12b7662b209c5f58d4a7bf548506212))


## v0.7.2 (2025-07-16)

### Fix

* fix: try to use cache on point and direction (#145) ([`b9110dc`](https://github.com/Krande/adapy/commit/b9110dc0febb5f83a1613bf2efe223769c3dcf9e))


## v0.7.1 (2025-06-26)

### Fix

* fix: ci-FEM path and update enum (#143) ([`f618684`](https://github.com/Krande/adapy/commit/f618684c9a422e7347d5efca67c0f3805f13dd1f))


## v0.7.0 (2025-06-26)

### Chore

* chore: bump prefix-dev/setup-pixi from 0.8.8 to 0.8.10 in the dependencies group (#141)

Signed-off-by: dependabot[bot] &lt;support@github.com&gt;
Co-authored-by: dependabot[bot] &lt;49699333+dependabot[bot]@users.noreply.github.com&gt; ([`ea07f86`](https://github.com/Krande/adapy/commit/ea07f860f579cbd67afa22680ded5ff8530a71dc))

### Feature

* feat: more primitives, frontend features and more caching (#142) ([`04c3066`](https://github.com/Krande/adapy/commit/04c3066338a98c734ff31f6e4142b0e815103fc8))


## v0.6.0 (2025-05-27)

### Chore

* chore: gxml write features for loads, bc, fix for plates by polygon def  (#139)

Co-authored-by: krande &lt;kristoffer_andersen@outlook.com&gt; ([`ad60cc3`](https://github.com/Krande/adapy/commit/ad60cc3a6b0827fd25ae6a22b7399c4e8b24a976))

### Feature

* feat: optimize viewer selection (#140) ([`2a93166`](https://github.com/Krande/adapy/commit/2a93166681d7c27ef5c14e2aa859ad52d0f2b9f5))


## v0.5.0 (2025-04-30)

### Chore

* chore: bump prefix-dev/setup-pixi from 0.8.3 to 0.8.5 in the dependencies group (#135)

Signed-off-by: dependabot[bot] &lt;support@github.com&gt;
Co-authored-by: dependabot[bot] &lt;49699333+dependabot[bot]@users.noreply.github.com&gt; ([`3d3d835`](https://github.com/Krande/adapy/commit/3d3d835cbf0bd205a9428bb12954798e999bd147))

### Feature

* feat: Add start for urdf loader and drop three-fiber (use threejs directly instead) (#137) ([`a9bc5dd`](https://github.com/Krande/adapy/commit/a9bc5dde3539fc909f05aa3b6d79133f45811f33))


## v0.4.4 (2025-04-16)

### Chore

* chore: fix ci-fem ([`a1466a6`](https://github.com/Krande/adapy/commit/a1466a6edeb2d511a51ee4fb42589ba8979eac0a))

* chore: use pythonpath instead of pypi in pixi deps and, bump pixi gh versions and bump frontend vite package ([`425c6ec`](https://github.com/Krande/adapy/commit/425c6ec5a8f5157a02182822d48cf1637b3cf79e))

### Fix

* fix: gxml export many groups (#136) ([`98fb68d`](https://github.com/Krande/adapy/commit/98fb68ded593c9710cac79e380821268042223a5))


## v0.4.3 (2025-04-07)

### Chore

* chore: fix nb path in docs link (#132) ([`8d85b59`](https://github.com/Krande/adapy/commit/8d85b5972e4e864d37bab7871b6a4c5f605bcc72))

### Fix

* fix: logging should only affect ada-py namespace (#133) ([`d719a72`](https://github.com/Krande/adapy/commit/d719a72052734656afbc7770354ec1fe2353e521))


## v0.4.2 (2025-03-27)

### Fix

* fix: update docs and make minor fixes to pipe modelling visualization. (#130) ([`5b3c102`](https://github.com/Krande/adapy/commit/5b3c102da40779c86f998dddc900d46ff016f275))


## v0.4.1 (2025-03-14)

### Chore

* chore: bump prefix-dev/setup-pixi from 0.8.2 to 0.8.3 in the dependencies group (#128)

Signed-off-by: dependabot[bot] &lt;support@github.com&gt;
Co-authored-by: dependabot[bot] &lt;49699333+dependabot[bot]@users.noreply.github.com&gt; ([`21f96c1`](https://github.com/Krande/adapy/commit/21f96c1fc3dfcc4fbaa72972414e354cb0c6dfd7))

### Fix

* fix: add renderer option &#34;trimesh&#34; and embed_glb (#129) ([`4eb6dd8`](https://github.com/Krande/adapy/commit/4eb6dd812952c0c97428fddf6ff4c23d05010dfe))


## v0.4.0 (2025-02-17)

### Feature

* feat: partial viewer updates and many small fixes and improvements (#127) ([`bb80914`](https://github.com/Krande/adapy/commit/bb809142957172a9ed992c8489f1fbdb9101c0da))


## v0.3.8 (2024-12-20)

### Chore

* chore: update docs ci ([`293f7c9`](https://github.com/Krande/adapy/commit/293f7c9cadb2ebbd5f526fc918d7bbe7dc9951e3))

### Fix

* fix: bug in tapered beam section handling (#123) ([`dd095f7`](https://github.com/Krande/adapy/commit/dd095f70ee9da0adfd52505fbff573bdbfee9ab0))


## v0.3.7 (2024-12-15)

### Fix

* fix: np complexwarning and string_ (#122) ([`66d5e67`](https://github.com/Krande/adapy/commit/66d5e67eeae7a87d1689e8cc32fe56eac592145a))


## v0.3.6 (2024-12-13)

### Fix

* fix: render fem lines and various bugfixes (#121) ([`e18db73`](https://github.com/Krande/adapy/commit/e18db73d78bb70094678d15043a8cf452d3f9b6e))


## v0.3.5 (2024-11-26)

### Fix

* fix: bug in ifc rendering with openings and cleanup (#120) ([`1cd0250`](https://github.com/Krande/adapy/commit/1cd025024063dd1245ed1b1db3e5cb803802c8e5))


## v0.3.4 (2024-11-21)

### Fix

* fix: Minor bugfixes and refactoring (#119) ([`ad22775`](https://github.com/Krande/adapy/commit/ad22775c1842522e0569065abdf6332c4f1cb4c7))


## v0.3.3 (2024-11-10)

### Chore

* chore: bump mamba-org/setup-micromamba from 1 to 2 in the dependencies group (#117)

Signed-off-by: dependabot[bot] &lt;support@github.com&gt;
Co-authored-by: dependabot[bot] &lt;49699333+dependabot[bot]@users.noreply.github.com&gt; ([`8d846e8`](https://github.com/Krande/adapy/commit/8d846e8cb15678812e314fb6a827695a95c023f3))

### Fix

* fix: gxml plate support, mesh-partitioning and viewer improvements (#118) ([`88e57cc`](https://github.com/Krande/adapy/commit/88e57ccd7ee6d68518b32c16fb4203105f0bb0f7))


## v0.3.2 (2024-10-10)

### Fix

* fix: procedural workflow (#115) ([`6368d4e`](https://github.com/Krande/adapy/commit/6368d4ef1c316d250b85e5337f03429a2de988b3))


## v0.3.1 (2024-09-27)

### Fix

* fix: update ci&#39;s using micromamba v2 and relies on caching (#114) ([`b156d53`](https://github.com/Krande/adapy/commit/b156d53a5c953fddc4616747bb35a66885c5866c))


## v0.3.0 (2024-09-27)

### Feature

* feat: update websocket handling, frontend updates, more bspline support (#113) ([`1b15c70`](https://github.com/Krande/adapy/commit/1b15c70f574e8bb01498813cf9e0346bc4ac23ca))


## v0.2.18 (2024-09-04)

### Chore

* chore: bump the dependencies group with 9 updates (#110)

Signed-off-by: dependabot[bot] &lt;support@github.com&gt;
Co-authored-by: dependabot[bot] &lt;49699333+dependabot[bot]@users.noreply.github.com&gt;
Co-authored-by: Kristoffer Andersen &lt;kristoffer_andersen@outlook.com&gt; ([`f5ad492`](https://github.com/Krande/adapy/commit/f5ad49279ef10152524d42401e343c9c8bb4b077))

### Fix

* fix: config rework (#111) ([`62980ac`](https://github.com/Krande/adapy/commit/62980ac06d66dd4ac0545981467dbc6ce022897a))


## v0.2.17 (2024-09-03)

### Chore

* chore: reduce number of pipes in profiling tests ([`91b7ec9`](https://github.com/Krande/adapy/commit/91b7ec9a76dacb4ee04c2627af42d4f1604bcddf))

* chore: add pipe ifc writing performance profile test ([`3dbac82`](https://github.com/Krande/adapy/commit/3dbac8296d77b4f1d202ad5c4869847a1a74f9ec))

* chore: increase number of objects for ifc write to 500 ([`fa7665e`](https://github.com/Krande/adapy/commit/fa7665e4cb76876fbe6492f897e9e633d315693e))

* chore: update tests ([`347ee56`](https://github.com/Krande/adapy/commit/347ee56d2d2d8e032bd55bb07447f78e9b349abe))

* chore: add ci profiling (#108) ([`6f6dca4`](https://github.com/Krande/adapy/commit/6f6dca4215585e43be30f073a85eccc06e564f90))

### Fix

* fix: ifc rel mat efficiency (#109) ([`3231486`](https://github.com/Krande/adapy/commit/32314869a695456c59231da6aca960e5d85cc2c8))

### Unknown

* update pixi ([`38aeb66`](https://github.com/Krande/adapy/commit/38aeb66968e486cc1ef6b789e17d2f7b16b4c820))


## v0.2.16 (2024-08-12)

### Chore

* chore: small update to pixi.lock and pyproject.toml ([`33e5972`](https://github.com/Krande/adapy/commit/33e5972fc74b97323becd75430d91433798a1dfd))

* chore: fixed mistake in quad element conditional in fem verifier. And added … (#106) ([`2a72f2a`](https://github.com/Krande/adapy/commit/2a72f2aff9207a04df859d7e8f86dcc662bd15eb))

### Fix

* fix: viewer liveness probe (#107) ([`f398eb5`](https://github.com/Krande/adapy/commit/f398eb50902008d7d93f2944d77972aa7c4962a2))


## v0.2.15 (2024-08-10)

### Fix

* fix: fem tester update (#105) ([`714afc0`](https://github.com/Krande/adapy/commit/714afc0eda96b286ea42126fcca04fc99c0f9523))


## v0.2.14 (2024-08-05)

### Chore

* chore: remove issue templates ([`fa146c9`](https://github.com/Krande/adapy/commit/fa146c982e2eaee0647d871819e1acece5d828be))

### Fix

* fix: make minor updates to add compatibility with ifcopenshell v0.8 (#103) ([`829c638`](https://github.com/Krande/adapy/commit/829c6380f8166cc9872969d307ac11ec03b90fa2))


## v0.2.13 (2024-06-26)

### Chore

* chore: allow manual dispatch of release ([`2eb966b`](https://github.com/Krande/adapy/commit/2eb966bce632881028745f969e85ac939ce1b986))

### Fix

* fix: bug in sesam fem reader that did not import larger sets (#100) ([`6e4af9a`](https://github.com/Krande/adapy/commit/6e4af9a75db9d10192e34122b456eeabcbe60197))


## v0.2.12 (2024-03-11)

### Chore

* chore: use develop branch of ci tool ([`233c75d`](https://github.com/Krande/adapy/commit/233c75d13269e9a881a28b0f904618824a1f90d6))

### Fix

* fix: pygfx axes helper (#99) ([`3aed586`](https://github.com/Krande/adapy/commit/3aed586299045df9726cde720660de37a8864019))


## v0.2.11 (2024-02-23)

### Chore

* chore: use pull_request_target when making tag on PR merge ([`5c796e1`](https://github.com/Krande/adapy/commit/5c796e1c6ff6dfa02ed438d8b8d58a7f816ec149))

### Fix

* fix: improve sesam xml writer (#96) ([`f16df5e`](https://github.com/Krande/adapy/commit/f16df5e96bc4b49e535f32a972e84b0c07ac7790))


## v0.2.10 (2024-02-22)

### Fix

* fix: concept masses (#95)

Co-authored-by: krande &lt;kristoffer_andersen@outlook.com&gt; ([`d07c9c8`](https://github.com/Krande/adapy/commit/d07c9c80670a3472ff5217a75612ce22af5d31e1))


## v0.2.9 (2024-02-21)

### Fix

* fix: bugfixes and minor updates (#94) ([`de5ffd4`](https://github.com/Krande/adapy/commit/de5ffd48258f7d46bcfb95c496174f2220296f28))


## v0.2.8 (2024-02-18)

### Fix

* fix: updated fem plugin arch (#92) ([`fb05a55`](https://github.com/Krande/adapy/commit/fb05a55fc3296755047962663166a314ad6cf46a))

### Unknown

* update formatting ([`37e5212`](https://github.com/Krande/adapy/commit/37e52127b5e72cff9d3af922e1b783645de946da))


## v0.2.7 (2024-02-17)

### Fix

* fix: viewer conda cli entrypoint (#91) ([`289554c`](https://github.com/Krande/adapy/commit/289554c3ddcc945bf37037eea9650c2f5b066b37))


## v0.2.6 (2024-02-16)

### Fix

* fix: code aster updates and abaqus reader/writer fixes (#90) ([`368fad4`](https://github.com/Krande/adapy/commit/368fad4961b3e24f35506294fb8553ac26d7ae44))


## v0.2.5 (2024-02-05)

### Fix

* fix: minor bugfix release (#89) ([`46f5b0d`](https://github.com/Krande/adapy/commit/46f5b0daf9c37149951be99672bc6de73e610f85))


## v0.2.4 (2024-01-31)

### Chore

* chore: fix ci pr review trigger event ([`6e3c7d9`](https://github.com/Krande/adapy/commit/6e3c7d93c4bd67a078a7fc84ffb6d3390e31f73a))

### Fix

* fix: added selection coloring and an info box for the selected object (#88) ([`7869156`](https://github.com/Krande/adapy/commit/7869156f3cd4f748d73b7c469314f71a30e030f7))


## v0.2.3 (2024-01-31)

### Fix

* fix: rendering packaging (#87) ([`0be1c28`](https://github.com/Krande/adapy/commit/0be1c28d3a8d2946b4c88ccd1f96276493f3e144))


## v0.2.2 (2024-01-30)

### Fix

* fix: react misuse and resulting camera bug (#86) ([`017148a`](https://github.com/Krande/adapy/commit/017148a479b7620e3f84e42e8e52d9a32bfeea26))


## v0.2.1 (2024-01-30)

### Fix

* fix: stability improvements to websocket handling (#83) ([`e1b39e7`](https://github.com/Krande/adapy/commit/e1b39e7a1e5a95de653686353be3c51f0e55de7b))


## v0.2.0 (2024-01-29)

### Feature

* feat: updated webgl renderer (#82) ([`2f4629e`](https://github.com/Krande/adapy/commit/2f4629e89670f0e50b859296b3bbe32f9edc2a79))


## v0.1.0 (2023-12-21)

### Feature

* feat: more rendering options and improved rendering pipeline (#81) ([`0fdde8c`](https://github.com/Krande/adapy/commit/0fdde8c7ba7672fb08ef4f4649105ae384c6724b))


## v0.0.44 (2023-12-13)

### Chore

* chore: add semantic release configs (#79) ([`957351d`](https://github.com/Krande/adapy/commit/957351dbbc4573626fb0aae893a2c822f3a1a75c))

### Fix

* fix: use a simplified variant of the workflows (#80) ([`85f034b`](https://github.com/Krande/adapy/commit/85f034b32fa5812b2a2dd98771ae4a591260222e))

### Unknown

* Fix/fem gmsh med bug (#78)

* add more tests of roundtrip of med written meshes

* fix deprecation warning

* minor change

* further investigation into mesh errors

* update conda with pinning kaleido-core to 0.1.0 on windows so that image-creation with plotly don&#39;t hang on windows

* refactor docker fem now that code_aster is a conda_package.

* add pytest

* fix failing tests

* do not add code-aster as a dep yet (should have multiplatform support first)

* add a pass/fail test variation dependending on the type of mesher

* bump version

* fix code aster cmd bug

* update tests dir docker -&gt; fem refactor

* bump version

* remove cache to force pulling updates packages

* make sure the channel_priority is strict

* rearrange env core yml

* do not run specific test on darwin

* fix lint

* loosen numpy patch pinning

* had to increase abs tolerances for linux ([`73974c0`](https://github.com/Krande/adapy/commit/73974c066b267a6a6146fd8bc0be27382b274471))

* Feature/geom core (#77) ([`b51db12`](https://github.com/Krande/adapy/commit/b51db127d79c394bc9920c3872b52b0a6bac9c02))

* Feature/batch step ifc (#75)

* ongoing work on improving the state of STEP parsing.

Also simplified logging by instantiating the shared logger 1 place instead of in every file

* further work on optimizing step to ifc conversion

* further work on optimizing step handling

* minor change

* test with gltf writer in occt

* add functional support for gltf conversion from step using opencascade

* add step to gltf writer [pre]

* fix unresolved reference and add option to choose step store units and gltf export units [dev]

* fix formatting and failing cli cmd ([`dbeb7f4`](https://github.com/Krande/adapy/commit/dbeb7f48827db87731be782eeaca702d691c96c8))

* Logging suppress (#74)

* move to pyproject.toml

* add a logging suppression capability

* bump 0.0.38 --&gt; 0.0.39

* ensure both pypi and conda pre-releases are properly converted to/from semver in bump script [dev] ([`a8748ad`](https://github.com/Krande/adapy/commit/a8748ada38fb2ae656b87730cb118b4af5b8c2b2))

* Move to pyproject (#73)

* move to pyproject.toml

* fix dev release pipeline ([`b3bf643`](https://github.com/Krande/adapy/commit/b3bf643a2d9052d5813a5124cf35515173e2a95a))

* fix another slip in the conda release action (#72) ([`e1c969d`](https://github.com/Krande/adapy/commit/e1c969da8db6a89dd3f53e488000fe2d62ac44d1))

* Gxml cleanup (#71)

* ensure that the release trigger is started

* minor refactor

* fix pr

* make linter happy ([`a2972d3`](https://github.com/Krande/adapy/commit/a2972d3acb974297ff3e79d5bec6e4ac0c3d5ec3))

* ensure that the release trigger is started (#70) ([`b3225e6`](https://github.com/Krande/adapy/commit/b3225e6522dc5fc0dc2eab38c522dbf253e86b22))

* Fix gxml plates (#69)

* add cProfile to the profiling suite [profile]

fix: bug in genie xml reader

* pr tests run only on prs

* do another profiling [profile]

* create a dev release [dev]

* create a dev release and profile [dev] [profile]

* fix: bug in step writer and angular profiles [dev] [profile]

fix: make scalene export json profile file

* try with a different output folder [dev]

* try with a different output folder again again [dev]

* fix bump script to pass None [dev]

* wip: improve genie xml reader of plates

* fix: support all types of flat plates in gxml reader that [dev]

* add a gitignore file [skip ci]

* update bumpversion to use only setup.cfg

* Bump version: 0.0.37 → 0.0.38

* update metadata.version and add a __version__ in the top init file

* make linter happy ([`1f1bb38`](https://github.com/Krande/adapy/commit/1f1bb38ff7825ff70d3566a7c797dd6736b23306))

* Make daily Ci testing faster and improve ci build sequence (#68)

* run tests faster

* restack channel priority on dev env

* use conda mambabuild

* use build string instead of separate packages

* Add the dev build flag to the ci test.yml

* split testing in full and core

* add core and full env yml files

* use regular setup-python in bump job to speedup build time and skip testing of packages when uploading

* start converting expensive properties into methods

* move the conditional upload check statement to job initiation

* Add profiling job to ci

* improved STEP writer efficiency

* Bump version: 0.0.36 → 0.0.37

* add support for progress callback on step and ifc exports

* minor fixes to genie xml reading

* make primary build run on PR

* add concurrency groups

* separate main testing routines from conda build

* fix: bug in writing ifcBeam with offsets actually changing the original coordinates ([`1d802ff`](https://github.com/Krande/adapy/commit/1d802ff5c1362205b3a474b6ff35aa259f7d2d05))

* Add ada-py-core and -test packages to conda build (#66)

* bump

* inverse conditional

* fix conditional main conda upload

* fix ci FEM not creating releases on PRs

* chore: split attempt to split into multiple packages

* Bump version: 0.0.33 → 0.0.34

* Bump version: 0.0.34 → 0.0.35

* chore: second attempt of splitting ada-py in subpackages

* chore: third attempt of splitting ada-py in subpackages

* chore: fix paths to test files

* chore: further work with splitting packages

* try to create dev packages [dev]

* reorganize so that imports don&#39;t break on &#34;ada-py-core&#34;

* add plotly and pytexit to core adapy

* rearrange order of package testing

* fix brackets

* fix top brackets

* add send2trash as a dependency

* add a basic iter function for gxml beams

* reorganize tests in core and full variants and

refactored meta.yaml significantly using jinja templates

* do not use {{ python }}

* remove pytest.ini

* update docker testing path and pytest ignore arg

* make linter happy

* Use try except block on easy_plotly go.FigureWidget

* add python-kaleido and calculix to core deps

* fix lint

* do not push to pypi on anything but pushes to main

* Bump version: 0.0.35 → 0.0.36

* remove branch ([`f399a6f`](https://github.com/Krande/adapy/commit/f399a6f6a20b06156cbb7ff331523febbbdb7c71))

* Merge pull request #65 from Krande/bump

Bump version: 0.0.33 → 0.0.34 ([`69a5a5e`](https://github.com/Krande/adapy/commit/69a5a5e5e49fef18ac4784c8b758bfe7507e35e9))


## v0.0.34 (2023-03-04)

### Feature

* feat: started adding support for bspline surface in bsplinesurface.py ([`a2ee34f`](https://github.com/Krande/adapy/commit/a2ee34f3d001343640e44100b48a0b185a0c3294))

* feat: add basic support for calculating centre of gravity from a Part object ([`f0e0527`](https://github.com/Krande/adapy/commit/f0e0527ad75fec0f1efc309a80aa38f69f08c4bb))

### Fix

* fix: genie xml containing sat data not in zipped blob causing failure ([`110e39c`](https://github.com/Krande/adapy/commit/110e39c11c55df5fae5dac179b34a6944ccf6c87))

* fix: update base image for fem testing ([`bdf8373`](https://github.com/Krande/adapy/commit/bdf8373739f46819313a2ee7037428c9aca4ced3))

### Unknown

* Bump version: 0.0.33 → 0.0.34 ([`727cc54`](https://github.com/Krande/adapy/commit/727cc54b9d1d63f9254d44bf573816e2558d996c))

* Merge pull request #64 from Krande/v0.0.34-dev

V0.0.34 dev ([`45c969e`](https://github.com/Krande/adapy/commit/45c969e49828de094af83ab371ce025d43020760))

* Merge pull request #63 from Krande/v0.0.33-dev

V0.0.33 dev ([`45fb677`](https://github.com/Krande/adapy/commit/45fb6775a3701e4d1600973770f7b563fa9367ae))

* Bump version: 0.0.32 → 0.0.33 ([`5ec8324`](https://github.com/Krande/adapy/commit/5ec83246b9351587b66df3976ac739cab5d7ebce))

* add support for copying materials and reading mass density factors from genie xml ([`3fa3150`](https://github.com/Krande/adapy/commit/3fa315030d0eddd1cad1755dcd6d097db3012fd8))

* wip: add example of more efficient conversion from step to ifc ([`2f50a0f`](https://github.com/Krande/adapy/commit/2f50a0f052518741bd6a520284bc4bf530cdda71))

* Merge pull request #62 from Krande/v0.0.32-dev

V0.0.32 dev ([`dd51b40`](https://github.com/Krande/adapy/commit/dd51b40c0b336f8cf78db7d9355695206b200779))

* fix bug in offset handling in genie xml import ([`dccfd5e`](https://github.com/Krande/adapy/commit/dccfd5eb1d13388522b6d4d46b6e4a48b2a9844c))

* further work on genie xml offset interpretation ([`3eb0607`](https://github.com/Krande/adapy/commit/3eb0607dcb314ca7a074e0c9bfd53b47da4e6e19))

* minor changes [skip ci] ([`483c298`](https://github.com/Krande/adapy/commit/483c298b8c1973b66278d1184f0650232a554440))

* minor change to femtest entrypoint ([`4396e64`](https://github.com/Krande/adapy/commit/4396e64835687483333b08e9c840dc16b6dce328))

* use a specific logger not global logging ([`b4d5f20`](https://github.com/Krande/adapy/commit/b4d5f203a28424cb79731bb81995ab039dfaf36e))


## v0.0.32 (2023-02-22)

### Chore

* chore: fix formatting ([`c8f8038`](https://github.com/Krande/adapy/commit/c8f803864a1a1d160cdaff0d9268622e5145fa4e))

### Unknown

* Bump version: 0.0.31 → 0.0.32 ([`4130f26`](https://github.com/Krande/adapy/commit/4130f265a3e432ca50b6c3b8b6813a73dba2c26e))

* feature: include offsets when reading genie xml beams ([`0c78457`](https://github.com/Krande/adapy/commit/0c78457d5572ef839b247207e75c7e9b2d51389d))

* fix get_eldata failing ([`e969b3c`](https://github.com/Krande/adapy/commit/e969b3c95b414e9d71f82d9f66b68bc841a77f89))

* remove removal of temp files ([`54aa606`](https://github.com/Krande/adapy/commit/54aa6063bc96675687dc46ac1e98908d02e9bb1c))

* bump mambaforge version ([`24849d2`](https://github.com/Krande/adapy/commit/24849d2f6c739d4eb7d1b2af5c529305373f1a4d))

* edit user in top level Dockerfile [skip ci] ([`92df9a6`](https://github.com/Krande/adapy/commit/92df9a6349aabedb9ff5236c9361b5065756d69a))

* add pandas to the base docker image [skip ci-main] ([`d2ac530`](https://github.com/Krande/adapy/commit/d2ac5306be1cd986e896fbeffbe0679f91290a2f))

* Add basic support for static FEM analysis (#58)

* chore: begin work on adding functional support for static analysis

* chore: write a new calculix frd result file reader inspired by https://github.com/rsmith-nl/calculix-frdconvert without any external dependencies

* wip: improving fem results handling

* chore: bump to build latest docs updates

* chore: fix channel order in docs packages

* chore: add myst_parser dep to docs pages

* Bump version: 0.0.29 → 0.0.30

* chore: setup static example and refactor fea results tests

* feature: add utils for sesam and abaqus for converting to readable formats

* chore: add tests for reading result files from different formats

* feature: add support for extraction of field outputs from abaqus odb into pckle files

* wip: adding support for field outputs from abaqus

* chore: add nodal values and reduce duplication of instance data

* chore: add export of explicit field location member in abaqus odb

* chore: add check for potential multiple section locations

* chore: add more analysis for fea results tests

* chore: refactored FEM shape handling

* chore: add more data to be exported from abaqus and further work on common data structure for fea results

* fix: shell and solid sections no longer breaks profile extraction

* wip: fea results data structure

* wip: improved fea results data structure and export of odb results

* wip: fea results data structure

* chore: add basic support for weld fastener

* wip: add sifreader

* chore: bump ci packages versions

* fix: add proper support for sub-contexts in IFC to provide the bare minimum IFC classes for ifc opening to show using blenderbim

* chore: almost done with gltf export from new fea results mesh class

* wip: sesam sif results support

* feature: minor update of results export support for sesam fea including nodal displacements

* chore: begin adding stresses for sesam fea

* chore: add more results files

* chore: begin adding stresses for sesam fea

* wip: stress export for shell elements

* wip: stresses from sesam fea

* chore: add 2 extra sesam result files

* wip: begin work on code check example

* wip: cc in fea

* wip: add support for export full hierarchies to gltf

* chore: remove adding meta to glb export

* Update ci.yml

* feature: add prototype fem line element splitter

* chore: minor reorganizing of spatial class.

Added mesh splitting on crossing beams

* wip: fix final issues before milestone release

* wip: improve sesam export

* wip: poc fea code check calc on stress/forces results

* wip: finalize fea results handling

* wip: fea results

* wip: test ada-py as a noarch package

* wip: fix for visualizing solid FEM elements

* fix: FEM visualization issue with hex solids

* wip: prep for next patch release. minor changes

* set up adapy dev daily docker image production

* bump adapy docker dev image

* feature: functional support for adding animations to gltf is now in PR for trimesh. Will add support for this in next release of adapy

* fix: if no duplicate points for normal plane calc do nothing with list

* fix: improved sesam results reader

* feature: change return type of get_by_element_id to ElementFieldData

* fix: section profile handling in STEP export is now using BaseTypes

* chore: make abaqus constraints import more tolerant

* chore: make FEM results visualization more tolerant

* Bump version: 0.0.30 → 0.0.31

* minor bugfix

* fix: bug in vis mesh creation when there is no physical geom, but there are FEM objects

* wip: adding tests for mixed fem viz

* incorporate fix from https://github.com/Krande/adapy/pull/59

* remove pre-commit

* fix failing test. And minor speed improvements in slow FEM import caused by recent changes

* improve py311 support

* chore: improve merging by properties of FEM sections by cleaning up unused element sets

* use * not x for ci package distros

* wip: fixing error in FEM viz export to gltf

* fix: improved export FEM to gltf

* do linting only on pull requests

* make test only depend on activate

* fix: merging by properties now take into account different horizontal orientation of beams

* fix: a few failing tests

chore: improve some of the error message handling

minor bugfixes

* Update ci.yml

* wip: add basic support for sat geometry

* fix linting and start adding basic support for SAT geometry

* fix: failing static FEM analysis.

* feature: begin adding support for writing genie xml

* wip: support genie xml writing

* wip: support genie xml writing. Functional support for writing beams and boundary conditions

* feature: add support for point masses in genie XML export

fix: read beam orientations from genie xml

* add extra files for testing [skip ci]

* fix: docker base image

* bump creation of base docker image

* use conda calculix package [skip ci]

* feature: add shorthand static method for creating a series of connected beams from a list of coords

* further work on compiling new docker image

* further work of next gen docker build

* minor sesam fixes and use micromamba in ci

* fix linting

* remove dev branch from ci trigger

* update linting based on black preference v23

* fix: do not include recipe and also print various ci stuff

* fix: always apply label &#34;dev&#34; unless it belongs to the main branch

* fix: try to echo more stuff

* fix: remove noarch marker (for now)

* fix: proper echo of ga text

* update codeql [skip ci]

* wip: use aethereng docker image as base [skip ci]

* wip: use aethereng docker image as base

* wip: fix linux subprocess run command

* wip: add build section in meta.yaml

* fix: fix docker code aster and calculix

* wip: fix fem testing

* wip: update FEM testing dockerfiles

* wip: moving away from outdated Results classe to new FEAResult

* wip: further work on updating the results pipeline for eigenvalue analysis

* fix: verification report

* fix: chmod for run_tests.sh

* fix: user root during chmod

* wip: be more explicit in femtests docker parent by adding sha

* wip: more work on fixing docker fem testing

* wip: change ownership of test directory

* fix: outdated mount paths

* wip: skip writing cache jsons

* wip: add chmod to temp directories

* fix: use updated date setting

* fix DATE env var ([`bfe7ef7`](https://github.com/Krande/adapy/commit/bfe7ef7eb3071b3cbbaa1c30e74d3f4ba494e576))

* Ifc handling (#55)

* wip: begin work of improving IFC handling in adapy

* feature: add support for reading ifc pipe straight segments

fix: bug in reading ifc files and then writing them after modifying the content

* feature: add limited roundtripping for pipe elbows. Improved roundtripping ifc property sets using proper types

* chore: begin rewrite of ifc handling

* chore: improve units handling

* chore: ongoing migration to IfcStore class handler

* chore: further work on rewrite of ifc handling

* chore: work on fixing vertex colored FEM analysis results export

* chore: make all tests pass before shifting focus on FEM improvements

* chore: add line segments for exports to gltf

* fix: add FEM line elements as line segment export to GLTF

* chore: remove toposort as a dependency as it was never used

* chore: fix fem verification report builder ([`14e14a3`](https://github.com/Krande/adapy/commit/14e14a3ab3f4d9bd818a83a2dc87d319548f830c))

* Pipeelbow (#44)

* added a jupyter notebook with a visual aid for debugging revolution of out-of-plane solids

* feature: add support for ifcrevolvedareasolid representing pipe elbows

* chore: loosen tolerance for intersection of line and circle in millimeters

* chore: add more descriptive value error

* chore: make curve tolerance more loose for line circle intersection ([`de1eda2`](https://github.com/Krande/adapy/commit/de1eda2c806a6343d4f251ff820524cd41ca8a8a))

* Update README.md ([`66d00d1`](https://github.com/Krande/adapy/commit/66d00d13c8958de102622f6042bc963950c2e1a1))

* Update README.md ([`2ff03c4`](https://github.com/Krande/adapy/commit/2ff03c4d2e4d2869df01f18fd62f44a777e2cd68))

* Update README.md ([`5b2adb7`](https://github.com/Krande/adapy/commit/5b2adb7b7a3cc21ff42b446402b7dfbcb869deb4))

* Update README.md ([`8e6a211`](https://github.com/Krande/adapy/commit/8e6a211d8ac3f8a68593d9afcb4af991e4b88e7a))

* Update README.md ([`4d25146`](https://github.com/Krande/adapy/commit/4d251462a19c24aa015a6d94dd36ab3fc5a67d1c))

* Merge remote-tracking branch &#39;origin/main&#39; ([`d543cc4`](https://github.com/Krande/adapy/commit/d543cc41b25d645dbe91db9684a81f03ad03a91f))

* feature: add example with gxml ([`10cbf8b`](https://github.com/Krande/adapy/commit/10cbf8b2e70ce590285324e33010afc5b08c495e))

* feature: support reading genie xml (#42) ([`34e10b9`](https://github.com/Krande/adapy/commit/34e10b91d8ed6d267a8d9cadbd3e3eb51e68c6a2))

* Update README.md

Now that conda-corge versions of ifcopenshell and pythonocc-core is updated to occt v7.6.2 I can make conda-forge a higher priority channel ([`298ee53`](https://github.com/Krande/adapy/commit/298ee5371ad00b4275d4c66df227944a1d0109c8))

* Add python 3.10 support (#41)

* fix copying of elements between IFC files

* fix: trying to add colour to ifc element when there is None assigned should not break IFC export

* fix: improved color import from IFC. Separate guids from IFC source so that one can edit global guid without loosing connection to existing IFC element

* feature: add option for STEP import to include shells (currently only imports solids)

* fix: make sure lack of associated style on ifc element does not break execution

* fix: improve color import from IFC.

* chore: add repr for Shape objects. Further improve IFC read/write capabilities

* chore: improve hdf5 reading by using context manager to always close file

* feature: support removal of plate objects and caching mechanism for vis meshes

* fix: missing ExportConfig resulting in nameerror

* fix: update geometry pointer to original IFC files to use ifc_guid

* WIP: vis mesh extract individual geometries inside IFC elements

* feature: improved lookup speed for global name search within assembly and other visual mesh improvements

* chore: cosmetics in Shape repr

* WIP: VisMesh rewrite.

* feature: improved hdf5 caching for vismesh

* WIP: optimize new vmesh creation

* feature: skip writing normals

* feature: test docs theme `furo`

* Sections, and how to write names to FEM files and compare properties (#40)

* feature: docs now using gh pages

* use proper shell

* do not activate env again

* fix: missing output dir in binder dockerfile.
chore: minor text edit in docs

* fix: reduce generation of duplicate IFC objects

* fix: linting and further reduce generation of duplicate IFC objects

* fix: minor chang

* chore: further reduce IFC element duplication when writing IFC files

* chore: fix linting

* add pre-commit config
update CONTRIBUTING.md

* chore: update dependencies to latest conda forge version of ifcopenshell and pythonocc-core

* add sponsor link

* fix: skip fem testing static analysis

* Bump version: 0.0.28 → 0.0.29

* fix: failing function ref in verification doc is fixed

* fix: formatting and invalid key for json export

Co-authored-by: Håvard Kristiansen &lt;39682335+haavahk@users.noreply.github.com&gt; ([`ef5746b`](https://github.com/Krande/adapy/commit/ef5746ba3ee979ac58316ed1f37499173ce850b1))

* stick version for all occt related to 7.5.3 ([`64ea998`](https://github.com/Krande/adapy/commit/64ea998afe008d0a2cdc4242cf08b4416e42671a))

* Bump to v0.0.28 (#39)

* More refactoring in FEM.abaqus. Add ability to convert Primitives to FEM models using Shell elements.

* Minor changes related to refactoring

* Fix face numbering for HEX elements. Minor refactoring

* Minor fix related to fem_to_concept_objects method not adding parents to materials.

* Begun work on improving support for reading ifc files

* minor changes to wall and wall inserts

* further small changes to wall and wall inserts

* Further work on ifc reading

* further work on proper IFCBeam reading

* Proper IFC reading of beams. Next up -&gt; Cardinality

* add functionality to read badly created IFC files (lack of name/tag on elements).

* Add test workflow for docker builds and azure acr

* Further work on masses in FEM

* Further work on improving FEM code stability and decoupling.

* Add option to write physical objects to fem directly without having to define assemblies and parts (creates dummy objects instead).

* Further work on packaging theory. Structuring into local and conda tests.

* prepare testing of snapshot versions of gmsh and pythonocc-core

* fix errors in missing references

* fix win/linux mistake

* Minor fix to version name

* Fix bug in surface set referencing

* Add support for Interface nodes updating Csys object upon merge

* Fix bug where default field and history outputs being set globally

* Fix sesam reader not importing masses due to updated mass element handling

* WIP: Further development on treatment of mass elements.

* Add sesam test file

* Update meta.yaml

* minor fixes and improvements to FEM

* minor update to test assertions

* Write something to start using Ifc instancing

* Start work on ifcmapped repr

* Bump gmsh dep

* Add example ifc file

* Begin work on visualization module

* Working sample of Instancing using MappedItem [WIP]

* Simplify method of turning off/on property exports to IFC

* Further work on revolved IFC beam and exporting to visualization formats such as threejs

* Fix custom json export

* Further work on revolved IFC beam

* WIP export to json and instances export

* Further work on instanced visualization objects

* Further work on IFC

* Add option for exporting to custom json using multithreading

* Set default color to white if trying to normalize something without color

* Prep for FEM viz export to json

* Fix minor bugs in calculix and code aster fem writers.

Continue work on custom json exporter for visualization

Calculix postprocessing is currently suffering from dll errors related to vtk package. Should consider skipping dependency altogether (if possible

* Minor bugfixes in FEM tests

* Further work on conversion of OCC to visualization mesh

* Fix bug in primitive shape units conversion

* Further work on adding features to FEM class and various FEM objects.

Changed FEM container of constraints from list to dict. Seems more user-friendly

* Changing typing for consistency, and added functionality for merging and splitting beams

* Minor fixes in abaqus reading

* Made changes to make tests pass

* FEM: Fix bug in reading/writing abaqus orientations

* Various improvements to fem module

* FEM: Minor improvements to usability of orientations, vector rotations and readability.

* Fix bug in point rotation transform.

* Fix formatting issue caused by outdated black version

* Try to simply swap order in channel priority from krande first to conda-forge

* fix formatting

* Change gmsh package dep to python-gmsh

* start on fixing code aster FEM analysis for static

* FEM: Reduce load in static fem test. Edit Code Aster load writer to not multiply with negative 1

* Further work on debugging dependencies

* Experiment with reduction in dependencies (#37)

* An attempt to reduce package dependency complexity.

Certain deps are only included due to a single function. Should revise

* Add to devops

* Fix failing tests.

* test occt &gt;= 7.6.0 as dependency

* Further work on visualization module and added support for editing section properties and updating the section props calculations

* Separate installing local adapy and pytest

* chore: test using conda build scripts and minor improvements to json export for visualization

* chore: Add conditional use of dev label on conda for testing experimental upstream packages

* chore: Use conditional to set env variable opposed to copying entire statements

* chore: remove no longer used conditionals

* chore: slight edit of conda build command

* chore: further work on conda compilation using fewer dependencies.

* fix: added support for penetration of piping objects using opencascade.

* further work on resolving dependencies

* fix: add support for visualizing joints and exporting it to STEP.

* fix: path makedir prior to bump

* fix: make live file if not exists

* chore: remove python version from name given that it is a noarch package

* chore: Use noarch path for exported package from condabuild

* chore: Try using newly created noarch packages of pytexit and pyquaternion

* chore: do not skip existing of pytexit and pyquaternion

* chore: bump

* chore: fix failing tests for linux

* chore: fix the last failing tests for linux

* chore: add test for reading STEP files.

* chore: add conditional use of native_pointer for importing occ geometry into gmsh

* chore: add minor user options to open and view model in gmsh when using the to_fem_obj method.

* fix: Add handling of pipe elements for new FEM mesh generation using native pointer

* chore: minor improvements in Beam initialization

* chore: minor improvement in exporting custom json related to visualization

* chore: Add option to return file like object in addition to writing to file

* feature: add ability to create custom json file-like object in addition to writing to json file.

* chore: change all tests writing IFC files to disk to reduce IO and to reduce testing time

* chore: reformat visualize module

* fix: now working merging of polygons for custom json

* fix: fix normals. Minor reorganizing of code. Created a PolyModel object

* chore: minor renaming of PolyModel adding

* fix: skip objects not able to convert to polymodel

* chore: lint

* chore: further work on custom json exports

* fix: import colours properly from IFC files. Also fix normalization of colours in colour_norm property. Further work on visualization module

* fix: bug in PolyModel merging fixed

* chore: further work on simplifying generating objects for visualization

* chore: WIP more work on exporting geometries for visualization

* chore: WIP further work visualization export

* chore: WIP visualization export and linting

* fix: WIP viz export and linting

* chore: WIP ifc guid creation

* chore: WIP mesh class AssemblyMesh will now be the core container of model objects designed for visualization only.

* chore: WIP - add example of export to binary + json visualization file set

* chore: Add ability to restart json conversion and skip already converted files

* fix: to_assembly_mesh exported twice the number of geometries due to error in get_physical_objects method

chore: rename to_assembly_mesh to to_vis_mesh

* fix: No longer export all physical objects within parts with a multilevel hierarchy multiple times

* fix: Multiprocessing now works. Translation of models happens after conversion step and no longer needs to be done before mp starts

* fix: merging by colours is not fixed

* chore: fix step export not exporting all subelements (including subparts).

* chore: change default behaviour of get_physical_objects to find all subelements in sublevels

* fix: regression in viz object output due to get_physical_object default change

* chore: add minor improvements in allowable arguments and defaults

* chore: WIP binary support

* chore: add more filtering options to get_list_of_files

* chore: test pre-commit linter service in gh action

* fix: edit spelling mistake

* chore: do not allow returning None and provide logging of error whenever a world has no parts.

* fix: when exporting to binjson, first remove all local files in temp dir

* fix: set int32 as export format for binary numbers AND do not use pre-commit linting (yet)

* add filter functions

* More robust modifications of attributes on Beam instance, and general enhanced readability (#38)

* Updated type hints for consistency

* Updated sections

* Updated some vector utils

* Some updates regarding beam and node

* Updates on node and containers for concepts

* Updating node refs

* Updating refs

* Updating section and taper

* Updating Beam

* Adding functions for sorting nodes

* add extra type hint for beam nodes and fix the failing test

* lint using black, isort and flake8

* chore: minor improvements to type hints and default config for viz exports

* fix: pass owner history to lower level ifc write functions opposed to use ifcopenshell to get it. This improves speeds significantly. TODO: Should move to a Ifc&lt;Type&gt;Exporter class system as opposed to always have to pass variables between functions

* chore: change default to always create zip-files during binary export

* chore: minor changes in defaults in PartMesh

* chore: start using a module-specific logger opposed to logging to root

* fix: noticing built packages are not tested against correct python version. Trying with conda_build_config.yaml file now

* fix: remove cache

* chore: experiment with meta.yaml

* chore: further experiment with meta.yaml

* chore: Do not build noarch. Use regular OS-specific packaging

* chore: skip python version in conda config and remove python jinja in meta.yaml

* chore: fix meta mistake

* chore: fix repr trying to print un-initialized attributes

* found incompatible packages for python 3.10

* fix: python 3.10 dev release for adapy on linux and windows

* chore: cleanup of vis export code

* feature: add STL export (requires trimesh installed)

* add method for reading already converted data

* fix: correct failing test on osx

* fix: linting

* feature: add support for gltf export

* add support for trimesh Scene export containing correct color and name of  objects

* add bumpversion as versioning mechanism

* Bump version: 0.0.27 → 0.0.28

* stick version for now occt=7.5.3 ([`37168ea`](https://github.com/Krande/adapy/commit/37168ea73f5aefc1fea250fa038fb0ab7a9f6380))

* Bump new release ([`e9cdbce`](https://github.com/Krande/adapy/commit/e9cdbce06406a6f1d322face0d0570dca2920b93))

* Merge pull request #35 from Krande/dev

FEM support for HEX/QUAD meshing, Bounding Boxes, Pressure Loads, __add__ operators ([`a7b7d33`](https://github.com/Krande/adapy/commit/a7b7d338cfa7441e92d8c2b3090e09d334e064eb))

* fix formatting ([`28ea53b`](https://github.com/Krande/adapy/commit/28ea53b5795f701ec4a56d640f46ceb735f5cbcf))

* Ready for PR ([`3b26d42`](https://github.com/Krande/adapy/commit/3b26d4242c6b6d278672658bedc8513372385ebe))

* Added HEX meshing as an option.

Added a working partitioning strategy-system which allows for re-usable mesh-recipes for structured HEX/QUAD meshes.

Updated Verification Report builder to split tables into geometric representation, element order and Hex/Quad v Tet/Tri meshes. ([`5994729`](https://github.com/Krande/adapy/commit/5994729dd0292c644e729e00d36c2f45a460cf2b))

* Fixed hex meshing of plates. Remaining work on beam hex ([`5b1fd3f`](https://github.com/Krande/adapy/commit/5b1fd3fa9c4b9de4f0c4de21b7c3291c7553b6c5))

* Fix quad meshing of plate with holes ([`6cc37c1`](https://github.com/Krande/adapy/commit/6cc37c1708a1e302b1e01b0ebb4b9f51c754f933))

* Fix bugs in merging materials and sections. Further work remains to ensure stability and adding assertions to tests ([`90e1faf`](https://github.com/Krande/adapy/commit/90e1faff64a50f0814192434c98532cbdfa03ff9))

* Further work on refactoring. No significant changes ([`362db3c`](https://github.com/Krande/adapy/commit/362db3ce2c7183a928fc6199ad32ccb34bac7b53))

* More refactoring.

Move ifc shape creating into ifc module.

Split structural.py into separate files for plates, beams and walls ([`3c60cb7`](https://github.com/Krande/adapy/commit/3c60cb7adbb675ed25c8b3ee8cf893a7bf738a0c))

* refactor walls ([`4201d24`](https://github.com/Krande/adapy/commit/4201d24ce06417a597748c7779180b138bb64fca))

* Fixed bug in usfos writer ([`1ae00f3`](https://github.com/Krande/adapy/commit/1ae00f323d798c6951469dc23c0c36fcb9fcca3e))

* Fixed regression in plate export. Added ifc material ([`181d99d`](https://github.com/Krande/adapy/commit/181d99d9b0f1d4ba29b7cb9eea979722b4e2b818))

* further work on Ifc reading refactor ([`eacc284`](https://github.com/Krande/adapy/commit/eacc284791f0962fe4ca6daf2768317983658989))

* minor changes ([`5a767e2`](https://github.com/Krande/adapy/commit/5a767e2183398332b2909723d35186a6c8a6d333))

* Begun refactoring IFC import/export. Reduce complexity by splitting and reduce code coupling. Ongoing work ([`9035e12`](https://github.com/Krande/adapy/commit/9035e1212a08d71a78b063c96f8cc5275e57a90e))

* try sorting files to keep consistency across platforms ([`5f307d1`](https://github.com/Krande/adapy/commit/5f307d134f5199354280671265f91b77524bfe8d))

* fix relative path error in get_list_of_files test ([`0047ba7`](https://github.com/Krande/adapy/commit/0047ba75b3be89558cabb4fc9434ed68c1a0097f))

* Add test for ordered sorting of files in get_list_of_files function. ([`897f4c1`](https://github.com/Krande/adapy/commit/897f4c12d0314bff53280fa2cc9a34dc14f463b2))

* minor changes ([`e8779d1`](https://github.com/Krande/adapy/commit/e8779d1466fe5914bdaa0fe87fcb6be883a3f5c3))

* Further work on FEM:

* Minor changes to InterfaceNodes
* Start to define HistoryOutput data structure
* Further refactoring of FEM formats
* Add safe delete option using send2trash when overwriting existing FEM analysis. ([`c7c632c`](https://github.com/Krande/adapy/commit/c7c632ceb4b6e2be5e1eaf7826a37bf73a22557f))

* minor changes [skip ci] ([`5271ad6`](https://github.com/Krande/adapy/commit/5271ad615e415ef54309130a89bc5b8441f75308))

* minor changes [skip ci] ([`d6e99db`](https://github.com/Krande/adapy/commit/d6e99db2294711acb95c7af3bcfd2bdf6ada7851))

* attempt to add user privileges to examples subdir for online jupyter on mybinder ([`d4385ee`](https://github.com/Krande/adapy/commit/d4385eed5711daa0f95bb381ef3f50db540027df))

* Minor changes ([`dacf0e2`](https://github.com/Krande/adapy/commit/dacf0e22d5ac71b5a24a2d9ce49cd02eb6d12164))

* Refactor FEM to .fem module. ([`a1b1d7a`](https://github.com/Krande/adapy/commit/a1b1d7a7b75c5d7f6834cf1db8cef760f5417d3f))

* Fix bug in building report. ([`f288722`](https://github.com/Krande/adapy/commit/f288722b7db5bdbd27753d65dd5c1e1f1187f355))

* Remove whitespaces ([`253e0c9`](https://github.com/Krande/adapy/commit/253e0c929fc18e8c54db1982b5a561fabe17c932))

* Add write to file of log from run output ([`e962f3f`](https://github.com/Krande/adapy/commit/e962f3ff7ac4b1cad1fb81cd5903dcf3cad60f09))

* Remove redundant quoutes ([`f0463ac`](https://github.com/Krande/adapy/commit/f0463ac18d834f16b3ee55a8f2d8cd7db29dac3a))

* Docker mount scratch dir and upload results ([`6cd9e82`](https://github.com/Krande/adapy/commit/6cd9e824e5e71896ba129d9d6b2e0b4e211c6504))

* Bind scratch dir for Fem Analysis also ([`f0f4f30`](https://github.com/Krande/adapy/commit/f0f4f30cdfacc88e9298c32f236f07d60aaaeec0))

* Simplify makefile and install latest paradoc ([`35d7096`](https://github.com/Krande/adapy/commit/35d7096eae01418053b390b5e0b8d38d1203a60d))

* Remove paradoc pip install cmd ([`ef282eb`](https://github.com/Krande/adapy/commit/ef282eb41c347c862fc56105d3f376c2502df06c))

* Run pip install using sudo ([`bf10a90`](https://github.com/Krande/adapy/commit/bf10a9030ae33d55e932fcddfd7a5b43730cd269))

* Run and build in 2 different steps [skip ci] ([`0d8b49f`](https://github.com/Krande/adapy/commit/0d8b49f855def73766c21fc4b966fcc47181a562))

* Separate build and run docker option in makefile ([`989424a`](https://github.com/Krande/adapy/commit/989424a332a098adac1703bb3a1c6dc128f80915))

* Apt get force yes ([`d3b9cd2`](https://github.com/Krande/adapy/commit/d3b9cd2d798eba37773c3ff887e1203c741810d1))

* Trigger ci-fem build on dockerfile change ([`c42b7d8`](https://github.com/Krande/adapy/commit/c42b7d83686c6cd81a2050fca640f0cf406c8094))

* Try different git install cmd ([`3fd08ca`](https://github.com/Krande/adapy/commit/3fd08ca5af1475187ddcc42c9454dcf48c4e7a02))

* FEM: Temporary fix bug in Code Aster reading set members twice. Source of bug is most likely in code aster set writer. ([`f2fbd5a`](https://github.com/Krande/adapy/commit/f2fbd5a30ee2ca0db7009a19cfed111b078753fe))

* Started refactor on code aster FEM ([`ad63112`](https://github.com/Krande/adapy/commit/ad63112ea7edf89c75910566362f09d0d0c48c6d))

* More refactoring within `FEM` and `materials` ([`1e2a259`](https://github.com/Krande/adapy/commit/1e2a259857fb9fefcdbaa537a7be896c072be9b4))

* further work on abaqus FEM writer ([`4d0e2f4`](https://github.com/Krande/adapy/commit/4d0e2f4a07343e5070b5097de4c7c2c042072050))

* FEM: Make Connector a fully fledged element opposed to a separate entity.

Further work on refactoring related to abaqus FEM.

Added exception handling for running analysis and feedback on Analysis failed with errors or not even started. ([`3cde924`](https://github.com/Krande/adapy/commit/3cde92447be585796d7210950631a171e8248256))

* Added a list of &#34;interface nodes&#34; on FEM object. The interface nodes should be evaluated when joining Parts/Assemblies with eachother. If the nodes are coincident with nodes in other part, then it will replace interface node (and its uses) for the coincident node. This way you build models seperately and define which points you wish to connect to other models (assuming you know the coincident points). ([`13aed28`](https://github.com/Krande/adapy/commit/13aed28c2e7e36eecbe827e8c042ebb7d367ecf2))

* minor changes ([`3f891c1`](https://github.com/Krande/adapy/commit/3f891c153e5a526a5d0879b8aab9e7220e9dc350))

* Fix regressions in FEM abaqus read/write. Further refactoring ([`aa87e43`](https://github.com/Krande/adapy/commit/aa87e43302d46ec3743a3a8158040ae93b625b73))

* And Even More refactoring of tests ([`69a1c17`](https://github.com/Krande/adapy/commit/69a1c17752c1a9a8053f4d6e5a157a7f5bf0fa3d))

* Even More refactoring of tests ([`6ca0542`](https://github.com/Krande/adapy/commit/6ca0542b7c84273ffd0549e0b3b40c6832c9b9ef))

* fix regression in abaqus reader/writer after previous FEM refactor ([`d2f0c48`](https://github.com/Krande/adapy/commit/d2f0c48310b55264306dfd2c1189fdf19dd6914a))

* More refactoring of tests ([`b41eba5`](https://github.com/Krande/adapy/commit/b41eba5d0f0439511b479d4952ae759ceae69f33))

* Adding support for FEM meshing with QUAD and HEX elements using gmsh. Ongoing work ([`923c450`](https://github.com/Krande/adapy/commit/923c450431ae8d7ebf1d4299cefb905588a858cc))

* Refactor ada.core.utils.py into more specific utility python file names. ([`30c925a`](https://github.com/Krande/adapy/commit/30c925a42944384c227e61eb64c5f1a593031f56))

* Refactor beam tests and redo implementation of sweeping beams using CurvePoly.

Another attempt to re-arrange report chapters ([`942da10`](https://github.com/Krande/adapy/commit/942da10163b357b051d736e8c38ae957d715a9d4))

* Fix chapter order in adapy verification report ([`54a591e`](https://github.com/Krande/adapy/commit/54a591ed15589cc4167c8050833a151cd434092d))

* fix formatting ([`bf69e02`](https://github.com/Krande/adapy/commit/bf69e02433a45c7a8886d64a1f6ed81d4dfa1d49))

* make tmp dir before mounting ([`d563bb9`](https://github.com/Krande/adapy/commit/d563bb9f8ec65e037894dc6675abe6ed09690cd9))

* use local bind during docker run ([`bd1170b`](https://github.com/Krande/adapy/commit/bd1170b4090f12ed843aa4f6500058255e1c7abb))

* update base docker image ([`8cadafc`](https://github.com/Krande/adapy/commit/8cadafc3fa47b9228438faa8b479cf9fd987d0aa))

* update base docker image ([`6196f9d`](https://github.com/Krande/adapy/commit/6196f9d7f70d0350e0a929c8ee5e6d8b540a4cd5))

* changed container block and add custom entrypoint ([`64a8b03`](https://github.com/Krande/adapy/commit/64a8b0394db1d3303bdc68dda28222fad211b107))

* Add new action pipeline with steps inside custom container ([`57c27db`](https://github.com/Krande/adapy/commit/57c27dbbc0ad8c4ff48d860f218597ca910199e5))

* fix format5 ([`e1af66e`](https://github.com/Krande/adapy/commit/e1af66e6e4076f95793e9685b6ce1d7620a1bdb4))

* fix format4 ([`cb30b5e`](https://github.com/Krande/adapy/commit/cb30b5e47f9e12d94580414b469d100d12d52c20))

* fix format3 ([`d27c964`](https://github.com/Krande/adapy/commit/d27c96423f2a97c8c349790e42f0b46a74cdff7f))

* fix format2 ([`b151cd2`](https://github.com/Krande/adapy/commit/b151cd2317f02c2c7b4c60eb8145b99cc01aecc7))

* fix format ([`72d53b4`](https://github.com/Krande/adapy/commit/72d53b46cc4688cbf31c807f34ce008aba0d87aa))

* attempt to copy verification report from docker container ([`ed2a4b0`](https://github.com/Krande/adapy/commit/ed2a4b09d7fb525070bef5d9ad4f8a898051c962))

* Add verification report for adapy in ci/cd pipeline ([`e135304`](https://github.com/Krande/adapy/commit/e135304dc343687c1affad027536db8528455794))

* fix ci ([`c350840`](https://github.com/Krande/adapy/commit/c350840adfecf969fe56a3460d00faf9708bb02d))

* Further fixes of bugs in the wake of start of big FEM element type refactor ([`ab31304`](https://github.com/Krande/adapy/commit/ab31304a6747ca9dcb94569d4926c76f007c106d))

* Fix bugs in the wake of start of big FEM element type refactor ([`a9e0faa`](https://github.com/Krande/adapy/commit/a9e0faaedb45c1756c5ad3b5d0dfafd60a054365))

* Ongoing refactor of FEM element type definition. Moving away from using Abaqus as base element description to a more generalized approach such used by meshio.

Fixed element number in sesam read.

Ongoing work on fixing shell element position when converting from element to plate ([`f4364f9`](https://github.com/Krande/adapy/commit/f4364f9f5049e7bac752fd788314578a600b486f))

* Merge remote-tracking branch &#39;origin/main&#39; into dev ([`3bd001d`](https://github.com/Krande/adapy/commit/3bd001d602d039512ad02baf156babac710ba341))

* Remove Execution of fem ([`d36aac7`](https://github.com/Krande/adapy/commit/d36aac74fbe256aec25489cb7b3ca9d84f7718b2))

* Minor update to examples ([`3e2227c`](https://github.com/Krande/adapy/commit/3e2227cc205b0893523d145f32123337cc9b406d))

* Functional support for assigning surfaces using the BoundingBox class in bounding_box.py for Primitives and Beams. ([`540b1ea`](https://github.com/Krande/adapy/commit/540b1ea66cbf7a66ef7db892a72796ff5330aa94))

* Ongoing work on BoundingBox class. ([`8afa0cd`](https://github.com/Krande/adapy/commit/8afa0cd85a03b3d5131c9dd3b6dbf792f4f83a2d))

* Merge pull request #34 from Krande/dev

More refactoring, FemSection merging, FEM pressure load assignment and bug fixes ([`dcb7f48`](https://github.com/Krande/adapy/commit/dcb7f4845bca35b0f52c94db507123682f7cce5f))

* Bump version ([`75d0ef0`](https://github.com/Krande/adapy/commit/75d0ef0cbe7c50d22e2f9eb5e1d38b8b8b7d04fa))

* update examples ([`8456cb8`](https://github.com/Krande/adapy/commit/8456cb83130a484882642c15d12cf62d36990a66))

* success on creating working surface assignment code for FEM pressure loads on elements.

Fixed bug in merge_sections_by_properties for FemSections.

More refactoring in Abaqus and mostly in FEM module ([`12dda94`](https://github.com/Krande/adapy/commit/12dda943c5c8b7285f0f2096e76709c74e2185ce))

* Successfully created functional FEM element surface assignment on element specific sides for tets ([`af93d7f`](https://github.com/Krande/adapy/commit/af93d7f672d449afda8c7bc09b3041b3a88bf45f))

* fix formatting and succesfully assigned correct element surfaces for test_surfaces.py. Now it must be understood and implemented ([`be66a41`](https://github.com/Krande/adapy/commit/be66a41775ccb08e84bc35b2f31e2823bf83de2c))

* Further work on assigning pressure loads of solid faces ([`900cbf1`](https://github.com/Krande/adapy/commit/900cbf103e17d43fb7a78f4bd4d07e3a6630ff34))

* fix path for make_zip_file in to_fem method ([`cbf0913`](https://github.com/Krande/adapy/commit/cbf0913fe74f851ea0b616031cdabaa4c26a4c5d))

* fix bug in eccentricity reading from Sesam. Ongoing work for surface loads. ([`c4add83`](https://github.com/Krande/adapy/commit/c4add83cd5a8d4c449f94b4ceebe5973b7c4a5ca))

* fix pathlib windows/linux ([`04921da`](https://github.com/Krande/adapy/commit/04921da31f8b8410c319737efc5c8874c1af2897))

* minor work on refactor tests and use pytest instead of unittest ([`284354b`](https://github.com/Krande/adapy/commit/284354b6ff57b217f453016338ae953c4289780a))

* fix error caused by misunderstanding &#34;IfcOwnerHistory&#34; causing a seg fault in ifcopenshell ([`13e53d6`](https://github.com/Krande/adapy/commit/13e53d6118e2b8240b7563a95533379d2b574b70))

* fix formatting ([`0d16b9a`](https://github.com/Krande/adapy/commit/0d16b9a3dd748ce3074989f80f9f4915e1386c7d))

* More refactoring ([`33464e6`](https://github.com/Krande/adapy/commit/33464e60c9862e7325adb348b075f40fb8b026d9))

* Fix bugs caused by ElemShape refactoring ([`2dd9d73`](https://github.com/Krande/adapy/commit/2dd9d730d550b8570258dcb691c33e73f50d095d))

* Simplify ElemShape class ([`35bc32b`](https://github.com/Krande/adapy/commit/35bc32b6d1d9f274567969fe2308818f379cb111))

* Minor text update ([`9857896`](https://github.com/Krande/adapy/commit/985789664a355582e6428d60b6020e516ecde5fb))

* Add material import for primitives. Start building test for assigning surface loads ([`064670d`](https://github.com/Krande/adapy/commit/064670dc2f322d0db1dcb20e26dfaeea072e3ec1))

* minor changes [skip ci] ([`6844d98`](https://github.com/Krande/adapy/commit/6844d987bd53b665c04c4252a6f8829d1b046251))

* minor changes [skip ci] ([`c15d6d1`](https://github.com/Krande/adapy/commit/c15d6d189b7c42c6cb04b4259b0e9ae0d213ec6e))

* Fix failing test due to difference in number of shell elements across platforms.. ([`d1d1dbf`](https://github.com/Krande/adapy/commit/d1d1dbf2f4591c4774f75df38b04a1216dbb0752))

* Add working prototype code for mixing shell and line elements. Line elements will now split surfaces in GMSH prior to meshing ensuring that all lines are connected in all nodes to adjoining shell elements.

Start to add Linear analysis for Code Aster. ([`be570e3`](https://github.com/Krande/adapy/commit/be570e3b6df45cb9b205058d3b6d29a36a2ef540))

* FEM: Add parent to fem nodes in code aster reader.

Add option to set source units of FEM file ([`505836a`](https://github.com/Krande/adapy/commit/505836ac416d123065a297c70d56d56d0c928331))

* Using placement as default input method for Plate orientation as opposed to origin, xdir and zdir (normal).

Created test to handle line/shell meshing to ensure line elements are connected to adjoining shell elements ([`44423df`](https://github.com/Krande/adapy/commit/44423df5d97f085eee28a81335c01dc9d2d7bfff))

* Added relative placement of objects to their parents. Now FEM, STEP and IFC will export to the absolute position based on its relative assigned positions to their parents. ([`2522a2a`](https://github.com/Krande/adapy/commit/2522a2a2bbaafe7edaae339b1b8350c56128edfa))

* Further work on merging FemSections based on their unique properties.

Added functionality to move and merge all Section and Material props into a single Part level.

Include unique Section and Material numerical id&#39;s

Update Usfos writer to use section and material ID&#39;s ([`1ad1b6c`](https://github.com/Krande/adapy/commit/1ad1b6c7793bffd2cdd13555c084ede93fc2ee76))

* Ongoing work with parametric modelling ([`eb599bf`](https://github.com/Krande/adapy/commit/eb599bf6b5fe601752f137a2ae35a18d413e0c5a))

* Ongoing work on parametric modelling ([`8b725ad`](https://github.com/Krande/adapy/commit/8b725ad6d40e06179a99ee9f38949748a83acc2e))

* Merge pull request #33 from Krande/dev

Support for IfcGroups and improved FEM beam section profile property calculations and testing ([`7a7a1c7`](https://github.com/Krande/adapy/commit/7a7a1c73ea0b0d5acc692c389117cb8481d0ed63))

* Fix formatting error ([`103a113`](https://github.com/Krande/adapy/commit/103a113e25b1c05e541850ed0332ae3cc388f122))

* prep for PR ([`dfa2581`](https://github.com/Krande/adapy/commit/dfa2581779cedd55e5dd01e177ad16d1cdd0ff96))

* Minor fixes to path resolving for FEM result and input files ([`c7b40ea`](https://github.com/Krande/adapy/commit/c7b40eaabc8c625f3de4184ee462a7a4ec134869))

* minor updates [skip ci] ([`121751f`](https://github.com/Krande/adapy/commit/121751fcea42fa2d937c7a699585d43158bd280e))

* Added support for IfcGroup ([`6515e09`](https://github.com/Krande/adapy/commit/6515e0916aa730bb3e07a19b4f7b129bd570c941))

* Further work on adding support for IfcGroup ([`f6624b8`](https://github.com/Krande/adapy/commit/f6624b85ed90067fe91973f914e9cd81cbc10aef))

* Add sets on Part objects. Try except _on_import() method when adding part ([`ac41a28`](https://github.com/Krande/adapy/commit/ac41a289ac4deadae95827c52a099c5dcb26690c))

* Further work on refactoring and bugfixes.

Begun work on improving use of springs and masses.

Fixed bugs in sesam FEM reader wrt to springs and masses. ([`617160c`](https://github.com/Krande/adapy/commit/617160c64775ffec5077f01d32471e6a06fed1f6))

* finished work on tests for section properties. Fix ci-fem running all tests (not just fem) ([`fad5e9d`](https://github.com/Krande/adapy/commit/fad5e9db059c21bf9e2b764bfcb3a6988392467d))

* fix bug in tests concerning FemSection and missing local_y and local_z ([`b2dc207`](https://github.com/Krande/adapy/commit/b2dc20751d36bf648afea8b5aca57ac831c0b574))

* Merge pull request #32 from haavahk/oct13_dev_fetch

Changed __eq__ on FemSection to filter out unique sections ([`8b445d6`](https://github.com/Krande/adapy/commit/8b445d6a979ee09d00d33730d48ee21adc5ca442))

* Further work on refactoring. Improve tests for sections. Support mass and cog assignment for shapes. ([`7ab43b9`](https://github.com/Krande/adapy/commit/7ab43b919beb3f9cb5e180c7e9d3d2fb36ba8693))

* Further work on handling eccentricities ([`b56e659`](https://github.com/Krande/adapy/commit/b56e6596cd02af58c0276c113cebc65a933dfd7e))

* Formatted ([`b477404`](https://github.com/Krande/adapy/commit/b47740422647abc74f194dfd213991f5ab25103c))

* Reduce number of FemSections, created mapping. Misc type hints added ([`ffa80e8`](https://github.com/Krande/adapy/commit/ffa80e8db7d9cc5b5a3b7dcc4466aa85ccd24e1e))

* Refactor fem.io to fem.formats and more work on hinges ([`0d1560e`](https://github.com/Krande/adapy/commit/0d1560e8a41f2dee12adb71e2f476e2b2dee82e5))

* minor change [make type hints in FEM compatible with python&lt;3.9) ([`c765c61`](https://github.com/Krande/adapy/commit/c765c61a78e794eb458d0d23b1295b7d78927f58))

* Ongoing work: Add basic test for hinged beam. Assert that related FEM elements are hinged. ([`99f7ad0`](https://github.com/Krande/adapy/commit/99f7ad00a93946753ff33c6f72da5597b80da91b))

* formatting fix ([`91f13eb`](https://github.com/Krande/adapy/commit/91f13ebba6cda45a14fc058e7d0df12cf3fd9ca2))

* Fix bug in hinge to coupling. Minor bugfixes in load writing in abaqus and sesam reading of nodes ([`def110e`](https://github.com/Krande/adapy/commit/def110e60d0d549c2cc42040095fd9d1f6a4de2a))

* refactor of eccentricity handling ([`2724bec`](https://github.com/Krande/adapy/commit/2724becdd3b11b59e790418432030b27f0c44c5f))

* Fix error in abaqus section writer missing shear modulus

Added calculated shear modulus in Material object

Introduce a new HingeProp class to contain Hinge-related information per FEM element ([`355c7ad`](https://github.com/Krande/adapy/commit/355c7ad7b32e88e4b33e3cb5df071886dca85e88))

* Refactored ifc_elem property to method get_ifc_elem.

Add method for merging Materials by properties

Add mores tests for materials, sections and masses

Significantly improve efficiency for large FEM models when exporting to Code Aster ([`dc62241`](https://github.com/Krande/adapy/commit/dc622419d6ee40a1579260be305d7950aa26e02f))

* minor fixes related to FEM masses and make preparations for fem_section merge method ([`29adcd5`](https://github.com/Krande/adapy/commit/29adcd5fa3ff0a26404e567d69f347328d4d68f8))

* Merge pull request #31 from Krande/visualize_results_experiment

A bunch of code improvement for FEM IO and further work on code refactoring ([`c7d19bd`](https://github.com/Krande/adapy/commit/c7d19bd36d8dc946bd9b46412a5b1a5ad167eeba))

* Refactor and experiment with splitting results class and visualization component is done. Ready for PR for version bump to v0.0.23. ([`8d9e327`](https://github.com/Krande/adapy/commit/8d9e3274527a1248c1f913ae34d1d25e312eb3c2))

* split results container and visualize results ([`ea96337`](https://github.com/Krande/adapy/commit/ea9633727eb83afeff72c13caedbfde6afeec0cd))

* Further work on improving export to sesam and improve overall code quality.

Added a &#34;from_step&#34; to quickly initialize an Assembly from only a step file path (this is in addition to existing &#34;from_ifc&#34; and &#34;from_fem&#34;). ([`a469b70`](https://github.com/Krande/adapy/commit/a469b70a47ff906f5228aa4ef7287b416e82d032))

* Add code security monitoring ([`f49fde9`](https://github.com/Krande/adapy/commit/f49fde9f047812c05a218aa5819af87f0d049e00))

* add support for node loads in sesam writer ([`cdcf560`](https://github.com/Krande/adapy/commit/cdcf560f7310b6b323fd114c2d1bc1c30a83084d))

* Further refactoring of FEM Step data and move solver specific options to a new subclass of &#34;SolverOptions&#34; per solver.

Start to remove all use of metadata as a data carrier in a FEM export process. ([`18481d6`](https://github.com/Krande/adapy/commit/18481d65739a1423a3423beaffcecf0f4f975c18))

* Fix broken reference in docker ada-fem tests. Minor fixes to abaqus writer ([`94e1a58`](https://github.com/Krande/adapy/commit/94e1a581914837e914d2cf41f63e6a8deb863a3f))

* Refactored FEM Step into more logical subclasses for each type of Step (implicit, explicit, eigenvalue or steady state) ([`71826e0`](https://github.com/Krande/adapy/commit/71826e00ab59fe5aa735a0f91d63e389759beedb))

* Further work on refactoring. Simplify Step definitions ([`f0a4b38`](https://github.com/Krande/adapy/commit/f0a4b386afc99cc134b23c73c16b16ab2bf270e6))

* Some tidying up and refactoring. ([`c3d25fe`](https://github.com/Krande/adapy/commit/c3d25fe842d9749b670a2cec280b8f929c7348b6))

* Add helper functions to quickly establish an assembly from a FEM file(s) or IFC file. ([`4d6ebe3`](https://github.com/Krande/adapy/commit/4d6ebe391e244e9df81f0e8decb53f599111cd3d))

* A bit more refactoring. ([`4a578d0`](https://github.com/Krande/adapy/commit/4a578d07c9af04f7db8ed8beece038e7b8ddfa8d))

* A bit more refactoring. Few bugfixes in example jupyter notebooks after refactoring ([`7a3fbfd`](https://github.com/Krande/adapy/commit/7a3fbfdb255b03fa16b4d3b486c43788c8ffb5b6))

* More refactoring of tests and attempt to simplify sesam writer ([`72b077c`](https://github.com/Krande/adapy/commit/72b077cbf75f22e400edd6d779e7cfc57a08a60d))

* Merge remote-tracking branch &#39;origin/dev&#39; into dev ([`5532e81`](https://github.com/Krande/adapy/commit/5532e81aeea38d0c794b065471bba73064a12753))

* Tests reorganized ([`5169b4d`](https://github.com/Krande/adapy/commit/5169b4d39d139d131083103c8cf96ca1aac3bda3))

* fix lint ([`76421d9`](https://github.com/Krande/adapy/commit/76421d942567ae3a994e30e4630fe40a3e0785b7))

* Fixed error in Iy section calculation for I girder beams. Added functions for downloading calculix and code aster to a set tools dir. ([`9151e57`](https://github.com/Krande/adapy/commit/9151e574dbdcbc70b4895bdf5b335e7cd008176e))

* FEM: further work on eigenfrequency analysis of reinforced floor ([`ceb8560`](https://github.com/Krande/adapy/commit/ceb85607226ed6b3d386a756e0bfbb41b08ebcda))

* Gotten further on identifying beam object converted to surface entities in gmsh ([`8e5e003`](https://github.com/Krande/adapy/commit/8e5e003ca102db9dd42e441375a54dc8957f63bc))

* Further work on gmsh entity identification in beam objects converted to shell elements in gmsh. ([`6c0ca6e`](https://github.com/Krande/adapy/commit/6c0ca6eb09149384395ce97334e39dd5117b09bb))

* Major refactoring of section profiles handling related to placement and orientation ([`7ed52ba`](https://github.com/Krande/adapy/commit/7ed52babb75f7ff979bad16cb3e593732142785a))

* further work on optimizing tests and a bit more refactoring ([`899f20f`](https://github.com/Krande/adapy/commit/899f20f198d45a04ede2ff81f46c1984a8add7f8))

* fix lint ([`80409a7`](https://github.com/Krande/adapy/commit/80409a7eb88b35a5b3b3d338908f62012c1d0a91))

* More refactoring ([`702f3a6`](https://github.com/Krande/adapy/commit/702f3a6a256893506889c48ca2143923eb5e2478))

* for now add more strict mesh size tolerances. Use tolerance in asserting number of elements for solid meshes ([`f699f0a`](https://github.com/Krande/adapy/commit/f699f0a993d959284831b07c61fad136dd3b0900))

* use tolerance for meshed elements ([`3565622`](https://github.com/Krande/adapy/commit/3565622b3335ea99aa011aface216fde6bd9bf1a))

* Cleanup of new meshing api and minor optimization of tests and stronger asserts. Will check for differences in meshing results using linux, macos or windows ([`fdee950`](https://github.com/Krande/adapy/commit/fdee950e70b90ed4828ab9bbf98e4852b43d2151))

* Start to add make new gmshsession api the default for handling of meshing.

 *Removed old gmsh class.
 * Created a shorthand method on backendgeom called to_fem_obj to make any physical object (for simple fem meshes only) to a fem mesh using minimal lines of code. ([`e915280`](https://github.com/Krande/adapy/commit/e9152806463c3ac4667a817983c3a60e21dc6648))

* Further work on FEM meshing with mixed shell and beam elements ([`0774444`](https://github.com/Krande/adapy/commit/0774444a203523c6eda7b07cf0092bc61a4d2471))

* start implementing support for mixing line and shell geom repr in new gmsh session api ([`361a6c4`](https://github.com/Krande/adapy/commit/361a6c4837bec774a3a07eebca930a2e6a6512bd))

* Included a sesam results reader for eigenfrequency analysis.

Added renumbering of elements in addition to nodes on the GMshSession `get_fem` method.

Renamed f_cycl to f_hz to make it easier to understand what is what ([`1d351bc`](https://github.com/Krande/adapy/commit/1d351bce4dad9c5fc8a00efab96758c5644396ee))

* fix regression in sesam fem export of concept info ([`f8bebf5`](https://github.com/Krande/adapy/commit/f8bebf5ea29579c08da58d5a59ea30e1644dd554))

* Add ability to read eigenvalue results from abaqus analysis.

fix fem_res_files not picking up explicitly defined scratch dir

Renaming of EigenMode values and fix rush-job in calculix dat file reader (so that it can be more general and also employed in abaqus dat file reading when extracting calculated eigenvalue information). ([`1134dcc`](https://github.com/Krande/adapy/commit/1134dcc897f4b7d555b9b8ccd9e120a25807db09))

* Fix recursive error in self.cpus in localexecute and formatting ([`7befb94`](https://github.com/Krande/adapy/commit/7befb9464285344476a93cf5216e463bf6437234))

* moved rotation matrix calc to transform class ([`e367cc9`](https://github.com/Krande/adapy/commit/e367cc93081082c3f8167765f8c49b989a984f04))

* FEM: Add influence distance as a parameter to constraint and for abaqus reader/writer capabilities ([`e76cacf`](https://github.com/Krande/adapy/commit/e76cacf5c323b5090249041d4fd302ac1ff2a64f))

* Merge remote-tracking branch &#39;origin/main&#39; into dev ([`c7f3b78`](https://github.com/Krande/adapy/commit/c7f3b78cad523d2518ea2e8f5ca48dda2bb55d9c))

* update readme with contribution part removed ([`73bf8d6`](https://github.com/Krande/adapy/commit/73bf8d65699af4f154668b1a8e675d6dcd885480))

* created contributing.md file ([`37064fd`](https://github.com/Krande/adapy/commit/37064fd17e6bdd499edd73cf2ab1d1b3a1f1162b))

* created code of conduct file ([`b07b195`](https://github.com/Krande/adapy/commit/b07b195ca4f3c345525f001f82f7b107b872e76c))

* more refactoring related to Results handling ([`e440f23`](https://github.com/Krande/adapy/commit/e440f239558f4cf9e4f20d4bd88c45841b7e30fc))

* fix bug in pyvista trying to run off_screen when not intended ([`34c5f65`](https://github.com/Krande/adapy/commit/34c5f65cb974f530c5f96a2ca3279fa7d6489228))

* Update base docker image to include latest dependency pyvista ([`e5f7fb6`](https://github.com/Krande/adapy/commit/e5f7fb623e5b6dbe39fca40ba5ad563cc070ce28))

* Merge branch &#39;dev&#39; ([`4aad6a8`](https://github.com/Krande/adapy/commit/4aad6a84a02d64bb6f81f79230f930b9c616e8fb))

* bump new base docker image ([`ffa449d`](https://github.com/Krande/adapy/commit/ffa449dc54455c874d170462105009c87c586b43))

* Merge pull request #30 from Krande/dev

Fix bug in pythreejs OrbitControls causing rendering not to function … ([`495327a`](https://github.com/Krande/adapy/commit/495327ae1ffbf84e94380c101a5547f043f85b45))

* remove failing tests (it is too experimental) ([`16ae2c6`](https://github.com/Krande/adapy/commit/16ae2c64f116b2a54c6f21feff85882408bf5516))

* Edit directory for testing to valid dir ([`45a2427`](https://github.com/Krande/adapy/commit/45a2427c4730210a4ef588d849c4ed1896729ad6))

* Fix bug in pythreejs OrbitControls causing rendering not to function in a jupyter notebook.

Add pyvista as a potential backend renderer and start refactor the rendering pipeline with a new api. ([`cb68ea3`](https://github.com/Krande/adapy/commit/cb68ea3c2b5c1cbac5099beddae2d0fd1f0d0e89))

* Update base image version ([`3448bfc`](https://github.com/Krande/adapy/commit/3448bfc3ae9cf768f52bab60d3d4308226dce986))

* Move copy step of env yml file to trigger new upload ([`d0cae63`](https://github.com/Krande/adapy/commit/d0cae635b7998419e8e866b9106246978df68c01))

* Bump reinstall of python packages ([`7dc00ee`](https://github.com/Krande/adapy/commit/7dc00ee336bb6d7df26e7d6399618e479311a156))

* Bump build of docker base ([`599f0ef`](https://github.com/Krande/adapy/commit/599f0ef3f0e31359c77c5b04f493814e1bf7d34e))

* Merge pull request #29 from Krande/dev

FEM tests pass, custom exceptions, pydantic and transforms &amp; instancing ([`5072d13`](https://github.com/Krande/adapy/commit/5072d136ef1ecf3cb43e38077b034fcac86a6563))

* FEM Improvements. All tests shall pass

* Calculix eigen read dat file on linux fixed
* Added support for Code Aster 2nd order shell elements.
* Fix README with wrong description of exe paths ([`581306f`](https://github.com/Krande/adapy/commit/581306f35259553c3a25438ea411010965ac8d8e))

* add missing init file ([`ec08e9b`](https://github.com/Krande/adapy/commit/ec08e9b8c7730705d1f2a5462885d97075ec4d91))

* Further work on FEM analysis ci/cd testing.

Only missing second order code aster shell elements. (gmsh only creates incomplete elements)

Add custom exception and compatibility checks for Code Aster and Calculix (typically raise exception when user attempts to create a fem file with unsupported element + step combo etc.. ([`a4f5c99`](https://github.com/Krande/adapy/commit/a4f5c991e4ba1764b61a7d9f273f3a9f29224890))

* Complete first draft of Transform class and implemented it into abaqus reader. A bit more refactoring. ([`c3c6bfd`](https://github.com/Krande/adapy/commit/c3c6bfdd320f404e2efba4cd6a2d642b6ef80179))

* minor change [skip ci] ([`1b66aa7`](https://github.com/Krande/adapy/commit/1b66aa726772932abf309b08c289cd0ad3cc8a36))

* Fix error so that it is raised an exception when no VTU files are found for calculix results. Started on transforms.py as a precursor to ifcmappeditems and instancing of models. ([`605e44b`](https://github.com/Krande/adapy/commit/605e44b51ee7b03d67a1d62d361c86d3649e29fa))

* further work on eigenvalue analysis and a bit more refactoring. ([`ee48462`](https://github.com/Krande/adapy/commit/ee4846291615c92bc1eb67dd704b8834a9e88567))

* Fix adding pydantic to github workflow ci-fem and add eig extraction for code aster ([`1766dec`](https://github.com/Krande/adapy/commit/1766decec2e8a3a03fd39687598fcb077d7249f7))

* Further work on refactoring

Create two-way link between ada physical objects and fem elements. ([`636b597`](https://github.com/Krande/adapy/commit/636b59782a088b00a133486825462d05d1265739))

* Update docker base ([`b48a68b`](https://github.com/Krande/adapy/commit/b48a68b419fd394051551488bf09b480a792daba))

* Further refactoring include test of pydantic.

Add fem concept classes for storing eigenmode data and extracting from FEM results

Add execute function support for sestra (sesam) analyses

Start work on custom exception handling ([`1a3b4e7`](https://github.com/Krande/adapy/commit/1a3b4e7be5f22008c2825b10449320986f793b94))

* More refactoring. Added frequency step to calculix. ([`2bc8295`](https://github.com/Krande/adapy/commit/2bc829521cabc072a1e743e4ef7a40edc16c6973))

* Moved error in calculix eig analysis from unable to read beam element to something related to the generated results file ([`ec757cb`](https://github.com/Krande/adapy/commit/ec757cb8ce20754615febe34be81385de7eac71b))

* Edit default second order shell in calculix to be S6 opposed to STRI65 ([`37f42f6`](https://github.com/Krande/adapy/commit/37f42f6cc53d22eff0c4a8f64435613c37fb697e))

* Merge pull request #28 from Krande/dev

Improved type hints, further refactoring and introduction of new mesh handling api ([`145119d`](https://github.com/Krande/adapy/commit/145119d64e0eb9b82073720be2d170d0b3241923))

* A bit more cleaning up. Ready to merge.

Will add support for higher order elements in code aster and calculix in next release ([`700337a`](https://github.com/Krande/adapy/commit/700337a67f9a20daa7fb05b9bf0de79320e6c917))

* Minor improvement to test error message ([`055b567`](https://github.com/Krande/adapy/commit/055b5671fe2dfb21460fc27d6afc5d14ccb4f0d0))

* Remove pull request trigger for FEM analysis. And return Results from to_fem as often as possible. Minor refactoring in calculix fem io ([`31e8bf1`](https://github.com/Krande/adapy/commit/31e8bf1c9794966d6e2f3f28b543d85b725002af))

* fix error in code aster. Add ci for testing FEM analysis ([`4ad3d9c`](https://github.com/Krande/adapy/commit/4ad3d9c2783a3dd8a1b5e8ae57263a547350cede))

* fix error in code aster ([`67cae59`](https://github.com/Krande/adapy/commit/67cae599ce28b05de3303dcb638ee86aab3ebb91))

* fix format ([`e9c75fd`](https://github.com/Krande/adapy/commit/e9c75fd7dac5b57c0b8c50807939f18926fb231e))

* Additional refactor and fix incompatibilities with python 3.8 ([`da7e066`](https://github.com/Krande/adapy/commit/da7e066b2c1b8ebe26cacdd7bbabfabec1bf81cb))

* Minor bugfixes ([`d7b470b`](https://github.com/Krande/adapy/commit/d7b470b028f713b8dbac35b12f53e55707f8c317))

* Refactoring, improve typing hints and reduce overall coupling. ([`2f59303`](https://github.com/Krande/adapy/commit/2f593036871dfde6ca2e7fcbc8dba667c05d8d9a))

* More cleanup, refactoring and stronger type hints ([`c45dc44`](https://github.com/Krande/adapy/commit/c45dc44a46ae0673b0011ae27d9df80c2ecba7f9))

* Further refactoring ([`77f9ea0`](https://github.com/Krande/adapy/commit/77f9ea0332ee203812b69f80f313730742d6c8d9))

* Refactored geom_repr variable usage from str to specific class type ([`9e384db`](https://github.com/Krande/adapy/commit/9e384dbc007b11732e7bb8881db727ed60df0297))

* minor update ([`99f7a57`](https://github.com/Krande/adapy/commit/99f7a577800cc833a5bf735ae2761ba7a971142d))

* Further work on refactoring and visualization. Mid work ([`a5e7800`](https://github.com/Krande/adapy/commit/a5e780024b262c19ade786b206850e59a400417f))

* Test with dataclasses are passing. A bit more work on type hints ([`4d4021b`](https://github.com/Krande/adapy/commit/4d4021b84379ca13c724064f06fcfb2c178da11f))

* working tests with FEM class using dataclass ([`5057ddb`](https://github.com/Krande/adapy/commit/5057ddbe1408992ad968d539696b5bbf40c22798))

* Experiment using dataclasses in order to improve readability ([`101dfdf`](https://github.com/Krande/adapy/commit/101dfdf1d2e19a9dd6ec8283e612384bbdc33cc0))

* further work on visualization module ([`49edc74`](https://github.com/Krande/adapy/commit/49edc741c741a6266b9e6e9c0e47852ef786a4a8))

* Minor updates. Updated Makefile to use proper local coverage testing ([`4351746`](https://github.com/Krande/adapy/commit/43517466ad23b20d381dd721c30dbfd8b18789e4))

* Merge pull request #27 from Krande/dev

Further work on refactoring and a new api for handling meshing using gmsh ([`a5a73eb`](https://github.com/Krande/adapy/commit/a5a73eb861e6a822c014587d609e1ad296d096ad))

* Major refactor of fem module and more Gmsh API improvements.

Included support for automating a series of GmshSessions using a GmshTask object making it possible to merge fem with different order, mesh size etc.. ([`abf2b5e`](https://github.com/Krande/adapy/commit/abf2b5e808fc527b5dd873451625e47a260d3f26))

* More refactoring and added support for solid meshing of Pipe wrt to FEM mesh creation. ([`0e1cd5b`](https://github.com/Krande/adapy/commit/0e1cd5ba3882f49928b54b211c88437f2745e69f))

* Partitioning with Cut Planes, primitive booleans and Second order elements

General

- Added support for bool operations on basic primitives in OCC (only supported in IFC before).

GMSH api v2

- Support for meshing with second order elements.
- Made a Gmsh Options class for improved type hinting
- Add support for using GMSH to partition (fragment) the geometry. ([`f4a03e4`](https://github.com/Krande/adapy/commit/f4a03e4298923ba0db0990f619f2bf41656a4e39))

* Further refactoring within FEM, visualize, material and concepts ([`75bfbbf`](https://github.com/Krande/adapy/commit/75bfbbfa94f57972e69b954228ea0083723d6e2d))

* started on refactor of visualization module ([`3bdda48`](https://github.com/Krande/adapy/commit/3bdda481b34027e851ddc34230a713837e776662))

* included support for meshing shape using new gmsh session class ([`00a2721`](https://github.com/Krande/adapy/commit/00a27211bb6ab8af753a044279d9a21af52345fd))

* started on moving and simplifying step export from base class to occ module ([`c4e69a4`](https://github.com/Krande/adapy/commit/c4e69a4b7ef5d5864443c2353e0849b78971b76f))

* Fix accidental error during refactoring of element &#34;beams&#34; to &#34;lines&#34; ([`21ab719`](https://github.com/Krande/adapy/commit/21ab719274522c2a6a19e42ad14c7b7eac5e32f3))

* Using new GmshSession class it is now possible to combine meshing of all geometry repr of beams and shell. Will add shape next ([`8f0e409`](https://github.com/Krande/adapy/commit/8f0e409a0c47357d1120c145fa8b9311506558cd))

* Further work on gmsh api handling

Begin adding support for multiple geometric representations at the same time in gmsh

Minor improvements to code complexity ([`ecf6480`](https://github.com/Krande/adapy/commit/ecf6480679d56117ffa38533b314aaf9518c7e63))

* New proposal for gmsh api handling ([`e3106e8`](https://github.com/Krande/adapy/commit/e3106e82eec987f913a79191074e132d74b2bc25))

* More work on joint detection and design. A bit more refactoring ([`67b468c`](https://github.com/Krande/adapy/commit/67b468c7c6bf3079116451883bf12fcf5cd11a7b))

* add local pytest and coverage in makefile ([`b4afd5f`](https://github.com/Krande/adapy/commit/b4afd5fbd4ee30f8064a9ab79153df3c5677317a))

* Change back to pypi upload only on ubuntu. [skip ci] ([`d9e33e1`](https://github.com/Krande/adapy/commit/d9e33e1c98d582c203e54f4ce3abedb6c8125f01))

* fix lack of defining shell in ci yml file and point to latest Dockerfile in dockerhub ([`7ed2237`](https://github.com/Krande/adapy/commit/7ed2237ea98fb51a9b52ccd94946335bd6ae7b17))

* Merge remote-tracking branch &#39;origin/main&#39; ([`72c7fae`](https://github.com/Krande/adapy/commit/72c7fae8dd6f524b296313231ca954ef6c8ef299))

* fix pypi upload error ([`b1a9c85`](https://github.com/Krande/adapy/commit/b1a9c85878b0ceb17e13c676eedd93141f678acf))

* Merge pull request #26 from Krande/dev

Major refactor, a few minor bugfixes and bump dockerized calculix from v2.16 to v2.17 ([`fc9d77b`](https://github.com/Krande/adapy/commit/fc9d77b59ee65723be70f7c332c3821fbd39b785))

* fix installation hint ([`6199418`](https://github.com/Krande/adapy/commit/6199418a820817f5b70738b187e272dfc70ff132))

* fix format ([`ad5c073`](https://github.com/Krande/adapy/commit/ad5c07352ab3a5a1ffa34e7ffd456fbc96f4dcc8))

* bump version and add `dev` as a trigger-branch ([`ec1ada5`](https://github.com/Krande/adapy/commit/ec1ada529e78c6ec75acd51b1a0891df8bb9e97f))

* here is some more refactoring ([`1342b93`](https://github.com/Krande/adapy/commit/1342b93b6041dbed91ad296e78c11259782e8277))

* More refactoring ([`283d178`](https://github.com/Krande/adapy/commit/283d178456c76438b4914eb98864a1c66d497629))

* Even further refactoring to reduce complexity ([`d2ce855`](https://github.com/Krande/adapy/commit/d2ce85555588ab34d791af5907b319b48460dbe8))

* Further refactoring to reduce complexity and method responsibilities ([`f5dbd15`](https://github.com/Krande/adapy/commit/f5dbd158e29262150d1474c149a8804ea4670f35))

* fix bug in example ([`fdb82fd`](https://github.com/Krande/adapy/commit/fdb82fd0486bdab329c7607a2db0c44e96d8f972))

* Improve package by splitting top level __init__.py into different logical files within ada.concepts. ([`0eaa5b8`](https://github.com/Krande/adapy/commit/0eaa5b80bbd7c8135b69afecfe4a3b1b42b5f699))

* simplify to/from fem by removing femio as a decorator to a more direct approach. Still room for improved code cohesion and downstream dependency injections ([`02d0eca`](https://github.com/Krande/adapy/commit/02d0ecaccf9a1443591efc75dcbbcc0a31b28099))

* minor edit [skip ci] ([`e54ca1c`](https://github.com/Krande/adapy/commit/e54ca1c3510ac9c94f999748527ff18f28cd913b))

* Update base dockerfile and edit gmsh silent option ([`ad63a5e`](https://github.com/Krande/adapy/commit/ad63a5eef556b04e5e4a8b1eefb6132e241583ed))

* update calculix from 2.16 to 2.17 ([`9d493e0`](https://github.com/Krande/adapy/commit/9d493e0430811fc2fc40f9d45cf0d752a01f442e))

* Minor updates to readme and update docker base image on latest changes to installation method (conda v pip) ([`7426875`](https://github.com/Krande/adapy/commit/7426875e35bbb15a9e75b09065433e695590866d))

* Merge pull request #25 from Krande/pr-0.0.17

Update to version 0.0.17

- Moved to conda packaging
- Started on new backend support using VTK and ipygany for FEM res visualization
- Further improvements to automatic joint identification and subsequent FEM mesh handling
- Various bugfixes in usfos and sesam refactor
- Added beam hashing for further improved uniqueness in beam clash check handling
- Caching: added support for caching &#34;up&#34; vector on beams ([`80cb8e9`](https://github.com/Krande/adapy/commit/80cb8e97cc8889b8325cb36305e39f10342ec13e))

* Version 0.0.17

- Moved to conda packaging
- Started on new backend support using VTK and ipygany for FEM res visualization
- Further improvements to automatic joint identification and subsequent FEM mesh handling
- Various bugfixes in usfos and sesam refactor
- Added beam hashing for further improved uniqueness in beam clash check handling
- Caching: added support for caching &#34;up&#34; vector on beams ([`692f7ce`](https://github.com/Krande/adapy/commit/692f7ce2873b6ca447d9eef96a5643f861f2f4ea))

* Merge pull request #24 from Krande/dev

Bugfix and minor refactor [release] ([`32ae9a0`](https://github.com/Krande/adapy/commit/32ae9a00992e728bf1cbbb13d4e5750d0fd2a82e))

* bump version ([`797a48d`](https://github.com/Krande/adapy/commit/797a48d6bddb732f5e3f559b45a6c6968a0bafac))

* Bugfixes: Fix major bug in offset and hinge conversion to eccentricity.

Improve Code complexity: Reduced sesam class and static methods into individual functions ([`25e4b59`](https://github.com/Krande/adapy/commit/25e4b596a2af024aa05dc6014224e88f72abbc91))

* Fix bug in merging FemSets taking forever with 100k+ elements in a set ([`b8156e1`](https://github.com/Krande/adapy/commit/b8156e1096958a6467190a9789d4d0e3d92995ff))

* Merge pull request #23 from Krande/dev

Updates to Joints, caching FEM and Model data to HDF5, formulas, beam element Support in Code Aster and more [release] ([`cb513bf`](https://github.com/Krande/adapy/commit/cb513bf5159c1126aa307ee97a3f81433672e48a))

* Bump version and ready formatting for PR merge ([`d552981`](https://github.com/Krande/adapy/commit/d552981ec55b725230f663877fd72c43fbcb267a))

* Merge branch &#39;main&#39; of https://github.com/Krande/adapy into dev

 Conflicts:
	src/ada/__init__.py
	src/ada/core/containers.py
	src/ada/core/utils.py ([`e163556`](https://github.com/Krande/adapy/commit/e163556ed4e81a9b6ed1039b451661bfe98c465f))

* Merge pull request #22 from haavahk/nodes_and_elements

Additional Nodes functionality and Node robustness ([`a3cebd6`](https://github.com/Krande/adapy/commit/a3cebd6a218970dbc49cb1fdf04c3aeb243a93d7))

* Further work on IFC Section import/Export ([`0e73022`](https://github.com/Krande/adapy/commit/0e730220029cd1bb2262449607cb6f4fb042a3df))

* Edited Node and Nodes wrt functionality and pr comments ([`fb55752`](https://github.com/Krande/adapy/commit/fb55752e91bfb1c1c85a2b588dd1278e7fb54518))

* Attempt to reduce code complexity and ability to add more detailed user information ([`c96b3bc`](https://github.com/Krande/adapy/commit/c96b3bc61aa7845d859ed7cf544acd39b7f47a4b))

* Minor bugfixes in code aster eigenvalue analysis step and related tests ([`a59e961`](https://github.com/Krande/adapy/commit/a59e96105ecf2882b6e7c05d9b39970c11ee3b9b))

* Added eigenfrequency analysis to examples ([`2826e0f`](https://github.com/Krande/adapy/commit/2826e0f7daa23ebbc2b69cfc84ea36848000fadf))

* Successfully completed first eigenfrequency of shell and beam elements using code aster

Created tests to verify eigenfrequency analysis results with analytical solution ([`c78f3be`](https://github.com/Krande/adapy/commit/c78f3be26b67cbdaeab03aff372ace10b7aebb6f))

* Start to add support for exporting Beam elements to Code Aster and also basic support for eigenfrequency analysis ([`2a36413`](https://github.com/Krande/adapy/commit/2a36413a5ac9031e3345b26fbe657475b9ac94c5))

* Add support for caching metadata

Simplify and make writing &amp; reading properties into metadata more consistent ([`0ed72e9`](https://github.com/Krande/adapy/commit/0ed72e9980d8315cba20cc73df7e89bfb53fd19d))

* Add support for caching FEM and model (limited to beams, sections, materials and nodes for now). Observed speed improvements of 200 x when reading IFC files (not saying the ifcopenshell is slow, but how it is used in adapy is definitevely slow.

Add option for removing elements ([`4f1fb4d`](https://github.com/Krande/adapy/commit/4f1fb4df1a2d8e1dd5c8ebaddb4d84a2bd350566))

* Coincident nodes at elems: method not working as planned ([`d42fe4e`](https://github.com/Krande/adapy/commit/d42fe4eeaa13c84673b5323e2d6b6feef7424917))

* Lookup in table as dictionary ([`9fee9a3`](https://github.com/Krande/adapy/commit/9fee9a35e8399b5a04cd60ac5a9981f8848db3c1))

* Add property export for shapes ([`c8d4c8e`](https://github.com/Krande/adapy/commit/c8d4c8e2466a3715ceda4d17c3d7963a87f86b60))

* Fix bug where only 1 side of connection was found! ([`2f3fe01`](https://github.com/Krande/adapy/commit/2f3fe0169024d24609fac573bada307c854943d7))

* Improved point tolerance handling ([`df76268`](https://github.com/Krande/adapy/commit/df76268d0d4f16dc7f1a98e337107d23c27a63be))

* Further work on auto joint identification ([`f98d238`](https://github.com/Krande/adapy/commit/f98d238c1173f91d480b563eedbfeb0cbed32bbe))

* Further work on automatic joint identification algorithm. Still long ways from being stable, but fixed bug with overlapping elements. ([`3e36e60`](https://github.com/Krande/adapy/commit/3e36e608b005b755c169bfe79b8e3f84104c03da))

* Further work on general beam mesh algorithm and minor bugfixes. Ongoing work. Highly experimental ([`47fa993`](https://github.com/Krande/adapy/commit/47fa993a231056dcaf32674b5c7b0385414c2b89))

* Further work on IFC FEM support based on ifc2ca project ([`7eb0c7e`](https://github.com/Krande/adapy/commit/7eb0c7eaee3a00ba5c499d241714c06d4a27f68b))

* Merge remote-tracking branch &#39;origin/dev&#39; into dev ([`810110c`](https://github.com/Krande/adapy/commit/810110c905a585e1c25e8486a7dbc7a103d98e12))

* IFC - FEM: Started on support for IFC structural FEM ([`2f6e011`](https://github.com/Krande/adapy/commit/2f6e01121bf43b12c655147ae28aab1ceaa24b07))

* FEM - Sesam: Fix wrongly passing radius opposed to diameter in GPIPE for sesam tubular cross section ([`c01756d`](https://github.com/Krande/adapy/commit/c01756d6078c426374db7e9b6ab8ccd3be197db7))

* Add algo for healing names for FEM only (not touching original Part names) ([`c351656`](https://github.com/Krande/adapy/commit/c3516569659ef0edd37880c8b362ec2a91a5afd7))

* minor bugfixes and reorganizing of joints ([`cefb3d2`](https://github.com/Krande/adapy/commit/cefb3d2c75d9fef0769a90db1813735ae6e5683b))

* minor changes ([`22b65c4`](https://github.com/Krande/adapy/commit/22b65c498638eb21f74e5d796e27e75a1bd4e34d))

* minor changes ([`be5f971`](https://github.com/Krande/adapy/commit/be5f9714bd76d1af8b5264531119bfc0b79c839b))

* Add section profile type HEM. ([`3cf3ae7`](https://github.com/Krande/adapy/commit/3cf3ae75796c86182ef32bc5c4724d8b47022fc5))

* general improvement of section handling and ifc import ([`a51ddb8`](https://github.com/Krande/adapy/commit/a51ddb806c5046f3adb850f1f693d3c913c3ce52))

* Minor simplification in cache. Small addition to section identifier ([`7dc2a4f`](https://github.com/Krande/adapy/commit/7dc2a4f5010012aaa0b25a3e0b4ea87d9f6778f3))

* Merge remote-tracking branch &#39;origin/dev&#39; into dev ([`6a4c378`](https://github.com/Krande/adapy/commit/6a4c378cf8d146b3a982e078de97e2577b4b7c58))

* Further work on cache module.

Fixed bug in groupby (needs to sort before grouping) ([`3027eec`](https://github.com/Krande/adapy/commit/3027eecebb0e7ecfe9e888e5690dd7f482984765))

* Updated name as the intention is to no longer just handles uniformly distributed loads ([`98863f3`](https://github.com/Krande/adapy/commit/98863f3139a7703a390c72f51ec6267db3e495dc))

* Add dev branch as trigger github action and add some formatting ([`953ae38`](https://github.com/Krande/adapy/commit/953ae3821900e1f27b1c6ed70e78c8917c3bcaae))

* Experiment with a basic structural calculation module mixing ada Beam, plotly and jupyter functionality ([`058a96e`](https://github.com/Krande/adapy/commit/058a96ed01b48a895d5e2df9a4614e3b6b487981))

* Node robustness ([`fef703b`](https://github.com/Krande/adapy/commit/fef703b75f5939e76661c4c83d5b5cf83dd803f9))

* Additional Nodes functionality and Node robustness ([`a330912`](https://github.com/Krande/adapy/commit/a330912b53994521a879daa94ebdbe992466c96c))

* second attempt at fixing bug in to_fem algorithm ([`7c3a3ec`](https://github.com/Krande/adapy/commit/7c3a3ec9d7cd1e9ba18fbc2c10bf9b0304d36e8a))

* Fix bug in to_fem algorithm ([`354887f`](https://github.com/Krande/adapy/commit/354887fde16d1a78ed395072fc8ed8b4a48d5ae4))

* add a newline ([`ed4d889`](https://github.com/Krande/adapy/commit/ed4d8890b3da5c12e37b4194c53603bd848f3ecc))

* Minor updates to README.md ([`e6cc353`](https://github.com/Krande/adapy/commit/e6cc3536d396556d3381d02c71aff6830176f3ce))

* Small update to file paths in README.md ([`92e91eb`](https://github.com/Krande/adapy/commit/92e91ebce8fe08adb40568047a34c1eeb6363d9f))

* Merge pull request #21 from Krande/pr-0.0.14

PR 0.0.14 [release] ([`24176ed`](https://github.com/Krande/adapy/commit/24176edbb6b1a116ba788866a46f7949aa6fdfa9))

* bump version to 0.0.14 ([`4f1a516`](https://github.com/Krande/adapy/commit/4f1a516422e363d63d65bdeb7fdcf60096a99911))

* Update README.md ([`a0622cd`](https://github.com/Krande/adapy/commit/a0622cd9c584b5a723e072569231bc5360eca0b3))

* Simplify joint eval statement ([`de7caa0`](https://github.com/Krande/adapy/commit/de7caa04089dcf5570b2e98ee5f3798c890337b0))

* minor changes to README.md ([`ba7db7c`](https://github.com/Krande/adapy/commit/ba7db7ca7b87170b04521b4cdcc03f6370fca928))

* Minor cleanup of example and ifc opening bugfix

Improved readability of basic_module.py

Fixed bug where the penetration detail of a Part object did not include subelements ([`15e2f88`](https://github.com/Krande/adapy/commit/15e2f88afcfb6d079e507c9ae36a350d44e575d5))

* Started looking into the use of IfcFastener for welds and bolts.

Will try to implement this on the SimpleStru Example and add a fasteners list on Part ([`d2aa241`](https://github.com/Krande/adapy/commit/d2aa2410b96c6235022bd460aea4c39dc78d8c02))

* Parametric Joints: Reset ifc_elem to None as default behaviour when building Joints ([`f4a710c`](https://github.com/Krande/adapy/commit/f4a710c11b5878efa88c08e22d3cde09f561fefe))

* Started looking into the use of IfcFastener for welds and bolts.

Will try to implement this on the SimpleStru Example and add a fasteners list on Part ([`9e8e09d`](https://github.com/Krande/adapy/commit/9e8e09da8b1faaa89dd24770868f23d4dd1e22e4))

* minor change ([`3eb6eef`](https://github.com/Krande/adapy/commit/3eb6eefe3692c3f25683deb6def8c2fad1534966))

* Parametric Joints: Reset ifc_elem to None as default behaviour when building Joints ([`c0275e1`](https://github.com/Krande/adapy/commit/c0275e15f69aeb740da1c5896b746f3f2b805d9e))

* Further testing of cardinality ([`db967e4`](https://github.com/Krande/adapy/commit/db967e4a75a2a751b3d35185ce93a4c27f8edad3))

* Update parametric model. Add support for ifcconvert ([`072b2e9`](https://github.com/Krande/adapy/commit/072b2e9889c1610fae942df5ec380bc357bfaede))

* Add test to demonstrate joint design work flow ([`a253154`](https://github.com/Krande/adapy/commit/a253154de1f6d51ea356b3b80dd659eb8cd963e3))

* Added example demonstrating basic parametric joint design workflow ([`bcbde3f`](https://github.com/Krande/adapy/commit/bcbde3fb928622aa27a5b5ef21129cbd42a7f8dc))

* minor update to Connection class ([`5677047`](https://github.com/Krande/adapy/commit/56770474a4f61247b538b3f79d00b267cea3f187))

* Minor edits to readme and cache logic ([`2a0d67f`](https://github.com/Krande/adapy/commit/2a0d67f86b46e3b6ddd9074c1cc67e90d0bfa356))

* Merge pull request #20 from Krande/dev

Minor fixes to tests and changing default tesselation tol to 1mm for IFC exports. ([`580a264`](https://github.com/Krande/adapy/commit/580a264e05003979e07a9667a9edf02de09bed53))

* Update tests assertion of nodes repr ([`638c705`](https://github.com/Krande/adapy/commit/638c7053f983160cc888d87c78672907abc53060))

* Merge remote-tracking branch &#39;origin/main&#39; into dev ([`51610c4`](https://github.com/Krande/adapy/commit/51610c4771510f333c3b8fb9a207fc7e9add91d0))

* Made a complete roundtrip of FEM nodes and elements using cache in HDF5 file ([`f95007a`](https://github.com/Krande/adapy/commit/f95007ae2f271c5ee99971389527ac3f91c18731))

* Started on cache unittest and experimental implementation ([`7c33922`](https://github.com/Krande/adapy/commit/7c339220f5dbc5496187f34b42b8e9d9953a1dab))

* Minor cleanup and set default millimeter tesselation tol to 1mm except for 0.1mm ([`275013b`](https://github.com/Krande/adapy/commit/275013bee369cbbc5029ae0c6268d2df4408e338))

* Minor updates to readme and small updates. [release] ([`ae265e3`](https://github.com/Krande/adapy/commit/ae265e325b1a25f60e9f0e28699fcc7d76c002e8))

* Merge pull request #19 from Krande/pr-pipes-cache-fixes

Improved Pipe class, cache module and various bugfixes and improvements ([`098cc12`](https://github.com/Krande/adapy/commit/098cc12a67cc58fc1a1f7ac7b315787508e01d5e))

* Bugfixes and formatting

Fixed error in COG calculation causing test_calc_cog to fail.

specify length and angle tol in build_pipe()

Freeze pythonocc-core and occt version ([`bf0178f`](https://github.com/Krande/adapy/commit/bf0178fecbc6b7197ca242d32839536aca9cc21f))

* Fixed export of tesselated pipe elbows ([`e1fd8df`](https://github.com/Krande/adapy/commit/e1fd8df9dd2bbe8d037e2d48af7f4afea2b4db30))

* Update all usages of Counter init integer count to represent actual start value. ([`fcfc148`](https://github.com/Krande/adapy/commit/fcfc1480eddb8f4b04dd17fa04c35659a24f1198))

* Successful creation of OCC shapes of elbows and straight segments. Still unable to create proper IFC elements (tesselated and parametric) ([`d23fab2`](https://github.com/Krande/adapy/commit/d23fab28be4714c7ebdd05eecf49f8a5ac661204))

* Further work on pipe classes ([`0c0f2fb`](https://github.com/Krande/adapy/commit/0c0f2fb72edafbc10256cf8a6f05eb8e7dfdf7f0))

* Further work on fixing pipe generation ([`0206406`](https://github.com/Krande/adapy/commit/020640620068e768367e8acbb4a618762a350d57))

* Started on implementing a cache solution for all FEM objects in the assembly using a HDF5 format.

Fix formatting. And added a few useful utilities ([`ed85dc2`](https://github.com/Krande/adapy/commit/ed85dc2bbbc84181c548ced38cc319ecf3b09c34))

* Added another more detailed example ([`bbc01e1`](https://github.com/Krande/adapy/commit/bbc01e18dd982f1e3b3e536145d92a7f9ddf53c2))

* Fix ifc metadata viewer ([`6d8e3ac`](https://github.com/Krande/adapy/commit/6d8e3acc9645a9847d4f19147b69a04519a91551))

* Fix bug in get_list_of_files() function ([`9dbf4fb`](https://github.com/Krande/adapy/commit/9dbf4fbc3f9a05c2244559fb9d4a508248bb58a0))

* Started on improved support for Pipe geometry creation ([`8ed4418`](https://github.com/Krande/adapy/commit/8ed4418406857b46e63643b5b29a631de8cdbece))

* Increase precision in bc magnitude floats ([`e9738ee`](https://github.com/Krande/adapy/commit/e9738ee91d691850d6272795028baa58b3be6b28))

* Minor improvements

added repr for Bc class

minor cleanup in BC string writer for abaqus ([`98152d8`](https://github.com/Krande/adapy/commit/98152d864b322810af8bb0d520e7953a3c8e1c77))

* Add function for visualizing aid for FEM Load ([`e515618`](https://github.com/Krande/adapy/commit/e515618c5c6747d4199c94705faa807cc02cd746))

* Fix error in mass calc. Change logging level for lack of FEM Results software support. And improve cantilever example imports ([`06f27a3`](https://github.com/Krande/adapy/commit/06f27a3d9411f01607c81c0b55a6a90bdbe08423))

* Minor improvements ([`abd0936`](https://github.com/Krande/adapy/commit/abd0936ff6a813628e1b86bbcfc5a97ce02b5529))

* minor reorganizing ([`1ac40eb`](https://github.com/Krande/adapy/commit/1ac40eb2661eaaa60d38f5938f64e3ffe5953860))

* remove more_itertools as a dependency ([`35334ca`](https://github.com/Krande/adapy/commit/35334ca78a0a3fa7f6edbb9e312e235a9991a171))

* Found error in local vector calc. Started on making shared calc_y_vec and z_vec from known local vectors ([`425e4b9`](https://github.com/Krande/adapy/commit/425e4b9db8c9c164c7b2daa8790cbdf49e7a29a8))

* Added option to highlight specific elements ([`0a74170`](https://github.com/Krande/adapy/commit/0a741705bb592e055f51af3618afaf453318b8e5))

* Formatting ([`118bdc0`](https://github.com/Krande/adapy/commit/118bdc0bdc3855ea0732ffcfed4077361475679e))

* Improved Jupyter renderering of FEM results

Added ability to visualize FEM Sets using vertex coloring. ([`441feab`](https://github.com/Krande/adapy/commit/441feabb0febd79d4eb0844dbdbf3a78079a2c5f))

* Fix bug in pipe rendering. Added Pipe info to repr ([`fda30c4`](https://github.com/Krande/adapy/commit/fda30c44e4f9ca74303fb469f191ef64fbeb9d20))

* Merge pull request #15 from Krande/PR-0.0.12

FEM results visualize support and minor Load and Abaqus improvements [release] ([`b019c4a`](https://github.com/Krande/adapy/commit/b019c4adbcca116291341953ca328d6b10c353a6))

* Fix error in Beam init giving wrong up vector ([`350b57f`](https://github.com/Krande/adapy/commit/350b57f2403e8ca4ec7f5a0efb2ff474c54d939d))

* Start on improving support for Pipe elements ([`2b09bbe`](https://github.com/Krande/adapy/commit/2b09bbe8b2b23520704350c5b5ea09836d7c9da0))

* Formatting ([`4322f9e`](https://github.com/Krande/adapy/commit/4322f9e6adf29dd25481c7049b02ced027162339))

* Move check of node numbers of elements to elemshape class. ([`c2aa2b4`](https://github.com/Krande/adapy/commit/c2aa2b43d50b4fba94e4fde93b4772efda794912))

* Added materials in get_by_name() method.

Minor improvements in code quality in Abaqus and HistOutput class

Minor Abaqus Write and Nodes.move() fixes

Abaqus: set written node str max decimal to 6 digits.

Nodes.move(): Fixed rotations around points that are not origin. ([`270201d`](https://github.com/Krande/adapy/commit/270201d91bf3622168515282576b8cc778032e20))

* Fix formatting. Add repr to Csys ([`4cdc1be`](https://github.com/Krande/adapy/commit/4cdc1be2152b334e2aa487b367e5c266f63bc054))

* Made a hack for changing output values in Results class in jupyter ([`8744813`](https://github.com/Krande/adapy/commit/8744813b9a6d217cbbb9fda2a4dbe6335561a180))

* Differentiate dofs and forces on Load class ([`6f5ed36`](https://github.com/Krande/adapy/commit/6f5ed36b24774dfa9d433132ae19b5933959e4ee))

* Integrated experimental Pythreejs Results viewer into to_fem return. Optional. Default OFF ([`dcdee9e`](https://github.com/Krande/adapy/commit/dcdee9e28677e03c1ecd570ca84b08d098c4b6e8))

* Further Work on custom pythreejs renderer ([`b229025`](https://github.com/Krande/adapy/commit/b22902567937c1cbf5d5eaaa2b08196ab0749fd9))

* Work on custom pythreejs renderer ([`a44593d`](https://github.com/Krande/adapy/commit/a44593d2ffb0d6b34acbb1eb8e1133561f380b48))

* Fix formatting ([`cea5ebe`](https://github.com/Krande/adapy/commit/cea5ebe7a60a5ef01aecf60c0040172db9e5f208))

* Showing deformed shape in pythreejs and allow user colour palette. ([`542a6f6`](https://github.com/Krande/adapy/commit/542a6f6e4fdc81ce8238f48a0391d44ebc24691a))

* Fixed errors in execute function of code_aster and calculix ([`460dcc9`](https://github.com/Krande/adapy/commit/460dcc94bc154855b4b545f663a191565d24c87e))

* Fixed error for abaqus execute causing error in test due to lack of finding abaqus installation ([`89b1dcd`](https://github.com/Krande/adapy/commit/89b1dcdc42ae19abac1378fe8b08917d80e9d93f))

* Created working prototype for visualizing stresses and displacements ([`4bc1dba`](https://github.com/Krande/adapy/commit/4bc1dba48ec9fc1502ae789e9482eccfd6ede9ad))

* Started on FEM results visualization ([`2c51d65`](https://github.com/Krande/adapy/commit/2c51d65d19feec8feee1c18e797e22c398cdcf67))

* abaqus: fix cload str using strip(). Always create batch files

bump version ([`10a7e49`](https://github.com/Krande/adapy/commit/10a7e4906c2f528ab592ffe776b7c61431dead1f))

* Merge pull request #14 from Krande/dev-0.0.11

Making default paths multiplatform and set minimum gmsh version in req [release] ([`53611b0`](https://github.com/Krande/adapy/commit/53611b00de48b9dfd96d7b88d8bea7844bb0c00d))

* Try pathlib Home instead ([`7db533e`](https://github.com/Krande/adapy/commit/7db533e4d61e9cf755d04e04701ca8f4dee40593))

* bump version. And set minimum compatible version of gmsh &gt;=4.8 ([`8961966`](https://github.com/Krande/adapy/commit/8961966e636db93cdcbb7d1606f85a9cd72fbf86))

* Merge remote-tracking branch &#39;origin/main&#39; into dev-0.0.11 ([`30d6345`](https://github.com/Krande/adapy/commit/30d6345a11386cf7acc96b63e7367f11be707a6c))

* Merge pull request #13 from haavahk/associate_close_nodes

Associate close nodes to single node and write local z to sesam ([`5c56e27`](https://github.com/Krande/adapy/commit/5c56e274c4ccd08c305e791e05f8f39edb768164))

* vol_cog: generator to tuple ([`57f556e`](https://github.com/Krande/adapy/commit/57f556e97dc7b6eadbb84eefdcbcc9bbc2b366e3))

* Associate close nodes to single node and write local z to sesam ([`c4673aa`](https://github.com/Krande/adapy/commit/c4673aaf63c1685accb012294a56a600c18fb1f6))

* Set default home path depending on which system is used ([`93a07d8`](https://github.com/Krande/adapy/commit/93a07d85486e3ff857e85c1943a5fca4002621f4))

* Bump version [release] ([`9364c9a`](https://github.com/Krande/adapy/commit/9364c9a1015bed24a89a135553fb3ef102b81e46))

* Merge pull request #12 from Krande/pr-0.0.10

Functional Code Aster support. ([`afc065c`](https://github.com/Krande/adapy/commit/afc065c6a248cbea49b1129f30b0eb568ac2025c))

* CodeAster. Add actual control of boundary conditions (not only ENCASTRE). ([`ca018c3`](https://github.com/Krande/adapy/commit/ca018c3445bf64646527ae885b2f6faa3031a5e2))

* Minor changes to workflow and pull request template ([`0c98553`](https://github.com/Krande/adapy/commit/0c985537aa8559e70d218b595cf0e6d5f53d48f7))

* remove workflow actions for separate calculix and code aster docker builds ([`7d05cdc`](https://github.com/Krande/adapy/commit/7d05cdc9bbce219784bcc112237752c6a171ee8c))

* Fix linting ([`628f507`](https://github.com/Krande/adapy/commit/628f5077382cb6edac71cb8a52974fa3b56a173a))

* general:

* Modified section interpretation of OD200x20 to interpret 200 as the diameter not the radius.

abaqus:

* Added read option for tie constraint
* Added write option for LOAD local csys ([`2e46c9b`](https://github.com/Krande/adapy/commit/2e46c9b0cb025ed8ed6b816ab9e8e98a7416b79f))

* code_aster: Include default export of stresses and strains

examples: output ifc files to a new output folder in the home dir ([`69c9cc9`](https://github.com/Krande/adapy/commit/69c9cc998bdd36a118f609b5ca99f4630ec44022))

* Built base image with calculix and code aster pre-installed

Edited cantilever example to include code aster analysis. Remove temp files from code aster container ([`ad6f922`](https://github.com/Krande/adapy/commit/ad6f922e976cb316a19905e9c159b377a6197787))

* fix linting issue ([`bb1730a`](https://github.com/Krande/adapy/commit/bb1730a232188f85d431c58539449be3e51dc45a))

* Code Aster generates working EXPORT, COMM and MED file

Code Aster: Added support for nonlinear material hardening data ([`c59c4d8`](https://github.com/Krande/adapy/commit/c59c4d8c0791daff7a1061112d8a34663563358a))

* MED IO support. Fixed bug in roundtripping element ids.

Started experiment with simplifying gmsh interface

Add verification of set information on roundtripping of cantilever example

Simplified FEM Elem object by removing inheritance from ElemShape making Elem much cleaner. Attached ElemShape as attribute to each Elem (with the actual visual edges and faces now stored on ElemShapes not Elem). ([`9cc604a`](https://github.com/Krande/adapy/commit/9cc604a151fcb43761ca56036cfa21bef713802c))

* Minor improvements to readability in abaqus reader. Minor changes to code aster and meshio writer. ([`9c2e23d`](https://github.com/Krande/adapy/commit/9c2e23df33f96f0313637435caa88835ec59c31a))

* More explanatory variable names ([`495fc3b`](https://github.com/Krande/adapy/commit/495fc3b8645f427efe01c44c0b8a886c01bda604))

* Updated conversion algorithm to meshio ([`6effa4d`](https://github.com/Krande/adapy/commit/6effa4dbce8039177b8bc1137118fb75c32010c8))

* Minor changes to BC import and change in parent for sets in cantilever example ([`f5895bc`](https://github.com/Krande/adapy/commit/f5895bcf9a6bf6ebb5665a428597b3ced44c268e))

* Add max id property on element container ([`5cdae3b`](https://github.com/Krande/adapy/commit/5cdae3b4cf2197fc3408e2cf40b42882b9589614))

* Minor fixes to docs. Small edit to io meshio writer. Added link to Salome Meca v9.6.0 installation files for windows (and linux) to README.md. ([`cf3d69b`](https://github.com/Krande/adapy/commit/cf3d69b624a7b9d1ff74326178edfc7d07e99f36))

* Merge pull request #11 from Krande/pr-v0.0.9

PR v0.0.9 [release] ([`bd8cc15`](https://github.com/Krande/adapy/commit/bd8cc1530781e9ad36c5068df8a90ccb0d08a0d7))

* bump version ([`e5da603`](https://github.com/Krande/adapy/commit/e5da6038e6c8b29eca5eb6bde024c974c2546c23))

* Slight improvements to text and fix of minor issues in docs, examples and README.md

Improved STEP import method. ([`b221286`](https://github.com/Krande/adapy/commit/b221286c1ee70a1e681fd29844657874bec8e6bb))

* Merge pull request #10 from haavahk/newest_remote_update

Update of Sesam Writer ([`c594ccb`](https://github.com/Krande/adapy/commit/c594ccbfbdd2ea9384fa8a4721a65580331b4a09))

* Formatting ([`3c14693`](https://github.com/Krande/adapy/commit/3c14693b1c8e6f35b65c93f3b51580932008ad90))

* Sesam writer updates ([`6842960`](https://github.com/Krande/adapy/commit/68429602db2337a6c874c0e161242380a62ca606))

* Merge pull request #9 from Krande/pr-v0.0.8

bump version [release] ([`eecf80e`](https://github.com/Krande/adapy/commit/eecf80e0827bb17699b143a7aa2871140e4150c5))

* bump version

add necessary dependencies to docs build

Update readthedocs yaml

Binder:

* edit location of temp folders.
* Added beam_with_holes example.
* change sha256 to latest ada/calculix image
* clear output from example

Minor split of logic in fem to meshio conversion

Started re-work on code aster writer

Added support for subclasses of shapes for rendering in jupyter.

Further work on support for MED writing for Code Aster. Added flag for using meshio MED writer (on by default).

Added repr for fem STEP object ([`328aea1`](https://github.com/Krande/adapy/commit/328aea1ca091a78040e3fba4a0380dd8cde64c7d))

* Merge pull request #8 from Krande/pr-binder-docker-linux

Pr binder docker linux [release] ([`87f5356`](https://github.com/Krande/adapy/commit/87f5356e519e6e707bfcde771e99e78225e27aff))

* Binder ref to main

Push to correct scope on dockerhub

Fix formatting on all files in repo

bump version ([`c951277`](https://github.com/Krande/adapy/commit/c951277889f4aeb6e5fbeec8745776caa8d9b8a4))

* Merge branch &#39;main&#39; of https://github.com/Krande/adapy into pr-linux-support-docker

 Conflicts:
	.github/workflows/docker-publish.yml ([`3844c26`](https://github.com/Krande/adapy/commit/3844c263525fc9d086e825400d0027c975b02a4b))

* Auto remove container after using it ([`91202f1`](https://github.com/Krande/adapy/commit/91202f11628ed736b64f3bfae6c540dbe3362f72))

* Added repr on primitives and penetrations ([`c066c49`](https://github.com/Krande/adapy/commit/c066c49458d33a3a174b8fe7885c404474c2c869))

* Create working Dockerfile and export to github packages

Docker support for

* Calculix
* jupyter

Added functional support for executing calculix on Linux

Renamed doc to docs, and included some basic info. Connected to readthedocs.

Added a Dockerfile and Makefile to do local testing on linux using docker. Added a CI workflow for testing package hosting

Add binder info to README.md ([`b5c8d5d`](https://github.com/Krande/adapy/commit/b5c8d5d4e85cacf691301aa6e9d1461873385c62))

* Create docker-publish.yml ([`1156813`](https://github.com/Krande/adapy/commit/11568139d0af929ad84e7ab6667a5571a39a0f0a))

* Remove note of lack of multiplatform support and add link to Binder for live demos. ([`06777f9`](https://github.com/Krande/adapy/commit/06777f97c7bc3a64fa5d8b253a504eaa4dd6b71f))

* Merge pull request #6 from Krande/multiplatform_support

Making ADA multiplatform. [release] ([`f8a4509`](https://github.com/Krande/adapy/commit/f8a4509568d7329f04ea6e1339ce6ba7e63ce796))

* bump version ([`cf4b320`](https://github.com/Krande/adapy/commit/cf4b320b2a783f8acebd20ccadff609787536f63))

* Making ADA multiplatform.

* Add CI testing for macOS and Ubuntu
* Ensure paths to work with linux as well as windows
* Removed all references to os.getlogin ([`e71729b`](https://github.com/Krande/adapy/commit/e71729bcf7abbe397682190da2f89afda19e9bbc))

* Merge pull request #5 from Krande/dev-0.0.5

Dev 0.0.5 [release] ([`10cf9ca`](https://github.com/Krande/adapy/commit/10cf9ca2c54c494c734f8371c9ecb1d7a42c7d25))

* Fix black formatting ([`6d0995e`](https://github.com/Krande/adapy/commit/6d0995e2ecd783ece951dedc6b9fa69e01010820))

* version bump ([`baaa1c6`](https://github.com/Krande/adapy/commit/baaa1c6d632838f0119c946a0c80846f2801a29a))

* Included option for parsing resolution to local renderer ([`14a4242`](https://github.com/Krande/adapy/commit/14a4242f913edd57e5d1d7482e26eea076a1b941))

* Fixed material units conversion.

Added two methods for proper collision handling of OCC geometries ([`6d556e6`](https://github.com/Krande/adapy/commit/6d556e60a63eea9114883afe161df9fba75d2321))

* Add logging of error when converting general beam to Beam object using convert fem to obj.

minor change to abaqus read grab_init_props ([`f524aca`](https://github.com/Krande/adapy/commit/f524acad032adcd71304c5323fc314ecac64544c))

* Merge pull request #3 from Krande/new_pr

Major refactor in FEM and abaqus + minor bugfixes ([`3c2115c`](https://github.com/Krande/adapy/commit/3c2115cc647fa41b1774b31c11909838e1c60df5))

* Major refactor in FEM and abaqus + minor bugfixes

Added support for exporting IfcBeam with eccentricites using a global…

Added &#34;include_ecc&#34; bool in the ada.config.Settings class.

Added option to skip beams/plates in convert fem to obj.

Cleaned up Beam class by removing edit method and &#34;original_n1/n2&#34; properties. These are no longer relevant.

Cleanup of Code Aster execute.py and writer.py. Now it builds all files in correct folder and uses the env variable location of code_aster executable.

Minor cleanup of all previous logger references.

Refactored remaining fem.io components to be located in individual subfolders where typical read/write is split into separate files.

For sesam FEM import the hinge2coupling was changed so that it adds couplings to assembly level and not on part level. Could

Fixed malformed environ passed when running code aster by passing os.environ directly

Major refactor for fem and Abaqus in particular in order to reduce complexity.

* Removed FemObjectInitializer, FemObjectReader and FemWriter
* Fixed Materials index algorithm (did not work before)
* Refactored Abaqus reader to consist of more concise functions only instead of complex classes.
* Moved all AbaFF instances to AbaCards. Could this information be used for writing as well?
* Fixed error in Abaqus writer where coupling orientation needed to be in all CAPS for it to be recognized during reading inp file. the ALL caps issue should be fixed on a more global way ([`2476740`](https://github.com/Krande/adapy/commit/2476740bd498aedc0ad1790b0373784bb7c86cb3))

* Test branch protection rule [release] ([`666ebf9`](https://github.com/Krande/adapy/commit/666ebf93fcb23e859149c1694b1f91e9f5377fef))

* Test Build Action with [release]

Test caching pip files

Use meshio[all] to include h5py dependencies

Included last pull request by haavahk before moving repo.

Fixed linting errors.

Updated environment.yml and added an example to readme. Removed math as dependency when numpy is used everywhere else. ([`5b8432c`](https://github.com/Krande/adapy/commit/5b8432c6caf7fb9b7fad1cd0403ee8b3f3828df4))

* Initial commit ([`df0e451`](https://github.com/Krande/adapy/commit/df0e451dc3f696311780e4f6eda609ce5b0d2bab))
