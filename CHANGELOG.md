# CHANGELOG


## v0.219.0 (2027-01-02)

### Bug Fixes

- **beams**: Put the centroid of a channel on its line, in the solid and the analysis model alike
  ([#863](https://github.com/Krande/adapy/pull/863),
  [`a662a31`](https://github.com/Krande/adapy/commit/a662a3162888cbc4e60cfcb030ff4c48d3d79ed0))

- **cad**: Key shape_cache by live object identity instead of GlobalId alone
  ([#889](https://github.com/Krande/adapy/pull/889),
  [`8decf61`](https://github.com/Krande/adapy/commit/8decf61bc329a782a4ae69506cdf4637899453b8))

- **clash**: Find joints in placed parts, of beams and plates, and give each an id of its own
  ([#854](https://github.com/Krande/adapy/pull/854),
  [`c7df213`](https://github.com/Krande/adapy/commit/c7df213a389c9289e3f441c9e5f9ae8c2a1d1252))

- **clash**: Judge contacts, connection rules and crevices alike in every unit and order
  ([#878](https://github.com/Krande/adapy/pull/878),
  [`baf9d77`](https://github.com/Krande/adapy/commit/baf9d77ada2e8ba035565084deac2dd18c76a161))

- **fem**: Compare results at decimal time steps, and say when values are missing
  ([#852](https://github.com/Krande/adapy/pull/852),
  [`dc2b2ca`](https://github.com/Krande/adapy/commit/dc2b2ca2554f6302de16f222859da7f8521ad3bd))

- **fem**: Include amplitudes, interface nodes, ref_sets and mesh units in model_digest
  ([#886](https://github.com/Krande/adapy/pull/886),
  [`2712456`](https://github.com/Krande/adapy/commit/2712456bd7eeb86574b19bed1124a1a8c3d1a71a))

- **fem**: Reuse a solver result only for the same model and a finished run
  ([#874](https://github.com/Krande/adapy/pull/874),
  [`6b42d1c`](https://github.com/Krande/adapy/commit/6b42d1cfcfff98a3f1dd6ca93d3482b1867b6346))

- **fem**: Weigh each shell element by its own area in space
  ([#855](https://github.com/Krande/adapy/pull/855),
  [`8b0988c`](https://github.com/Krande/adapy/commit/8b0988cffac29ae5a83b190b615b54f90ec45bc1))

- **fem**: Write every set, constraint, contact and point mass weight to Abaqus and CalculiX
  ([#872](https://github.com/Krande/adapy/pull/872),
  [`25fa7ec`](https://github.com/Krande/adapy/commit/25fa7ec8bb26de5b0261a915d34b70c807a0daab))

- **fem**: Write loads and three-node beams whole: pressures on picked shells, line loads, Usfos
  beams ([#853](https://github.com/Krande/adapy/pull/853),
  [`c481490`](https://github.com/Krande/adapy/commit/c4814907bd40f38336b248c0d0067c420d893aa1))

- **ifc**: Build closed tessellated bodies as solids, and keep the holes in faceted ones
  ([#860](https://github.com/Krande/adapy/pull/860),
  [`65f5eb8`](https://github.com/Krande/adapy/commit/65f5eb8409fca35ccfa2ac01660285786ab63c23))

- **ifc**: Convert the kept IFC file when a model's unit changes
  ([#876](https://github.com/Krande/adapy/pull/876),
  [`abd74fa`](https://github.com/Krande/adapy/commit/abd74faa9bfeed0c6f538fb5a630077f06b7dc33))

- **ifc**: Preserve metadata and material for non-member products when members=False
  ([#885](https://github.com/Krande/adapy/pull/885),
  [`17c8414`](https://github.com/Krande/adapy/commit/17c8414f554d9f98cfcfedae8f921b82cdc27229))

- **ifc**: Read an upside-down T outline with the stiffness of the T it is
  ([#862](https://github.com/Krande/adapy/pull/862),
  [`e47f727`](https://github.com/Krande/adapy/commit/e47f7276b3018408bcc1bd2b9ffb5c16cdd1973b))

- **ifc**: Read every item of a body of several items
  ([#880](https://github.com/Krande/adapy/pull/880),
  [`e8399de`](https://github.com/Krande/adapy/commit/e8399dec7b2530511e4b863e8b4e38f04e5d7868))

- **ifc**: State millimetres in every way of writing a model in millimetres
  ([#859](https://github.com/Krande/adapy/pull/859),
  [`a207cb7`](https://github.com/Krande/adapy/commit/a207cb73bc69fa999cbe57f9ed90f13e18b65b03))

- **ifc**: Write round holes as round solids with the native writer
  ([#877](https://github.com/Krande/adapy/pull/877),
  [`ab01abe`](https://github.com/Krande/adapy/commit/ab01abe3dfdce26e7217a0d1ccd3249edb013613))

- **rest**: Ask the same question for every read of a run's files and requests
  ([#856](https://github.com/Krande/adapy/pull/856),
  [`d33971c`](https://github.com/Krande/adapy/commit/d33971c8521e2215f45ee22aed0388b034e661eb))

- **rest**: Ask who may see a simulation run in every route that uses its files
  ([#857](https://github.com/Krande/adapy/pull/857),
  [`96f27f5`](https://github.com/Krande/adapy/commit/96f27f57846566067987d348693ccbb82a7c93b5))

- **rest**: Enforce shared storage-key access checks on FEA objects and key-reading routes
  ([#888](https://github.com/Krande/adapy/pull/888),
  [`2f88aae`](https://github.com/Krande/adapy/commit/2f88aaeaf11d52f6cf098f25c51aa9914d82fc1d))

- **rest**: Require admin or publisher to delete shared published assets and sources
  ([#887](https://github.com/Krande/adapy/pull/887),
  [`70730e4`](https://github.com/Krande/adapy/commit/70730e48cb641959b1057ed91351846b4285c902))

- **units**: Convert every length of a model when its unit changes
  ([#875](https://github.com/Krande/adapy/pull/875),
  [`52c3b16`](https://github.com/Krande/adapy/commit/52c3b1663a97fbd546755d541042d5f321287270))

- **units**: Keep material properties in SI and convert density and metadata lengths
  ([#883](https://github.com/Krande/adapy/pull/883),
  [`b3041cd`](https://github.com/Krande/adapy/commit/b3041cda3a36cfd3b2b27ff1f942760d26ca25c5))

- **viewer**: Open About, shortcuts and export from the command palette in every layout
  ([#867](https://github.com/Krande/adapy/pull/867),
  [`057be5d`](https://github.com/Krande/adapy/commit/057be5dca107adb5da3fa936218ceee2316eb602))

- **viewer**: Say so when the 3D graphics, undo, an export or the object list fails
  ([#866](https://github.com/Krande/adapy/pull/866),
  [`8fe9c48`](https://github.com/Krande/adapy/commit/8fe9c48ed77b3d201fc1c9d080e8639b94d3f912))

- **viewer**: Show one bottom sheet at a time on a phone
  ([#865](https://github.com/Krande/adapy/pull/865),
  [`20d725a`](https://github.com/Krande/adapy/commit/20d725a786324c87799d9e4a2df4843e771206d8))

- **viewer**: Show what was drawn in the stats panel when the GPU does the culling
  ([#870](https://github.com/Krande/adapy/pull/870),
  [`1dcb04b`](https://github.com/Krande/adapy/commit/1dcb04bc9728090b3bc9829df7d967ccfe225b68))

- **viewer**: Tell a file from disk or a shared copy from the stored file of its name
  ([#882](https://github.com/Krande/adapy/pull/882),
  [`e42a5e9`](https://github.com/Krande/adapy/commit/e42a5e9f8189279f8c4707e59c1e25e79642404d))

### Chores

- Rebuild the viewer bundle
  ([`7fc74fe`](https://github.com/Krande/adapy/commit/7fc74fe15adbd693b8b2d4a424b57db769a00b28))

- **cad**: Move the last two meshing repairs out of the visualisation into the CAD layer
  ([#879](https://github.com/Krande/adapy/pull/879),
  [`bd019a7`](https://github.com/Krande/adapy/commit/bd019a79578be0a7243db0ca47d10afd67e8f8fc))

- **deps**: Bump the dependencies group across 2 directories with 2 updates
  ([#792](https://github.com/Krande/adapy/pull/792),
  [`e3d1370`](https://github.com/Krande/adapy/commit/e3d137094115437f86154a3de6947060b05b624f))

- **packaging**: Build the viewer in the release, and open the packages before they are published
  ([#881](https://github.com/Krande/adapy/pull/881),
  [`2b3294a`](https://github.com/Krande/adapy/commit/2b3294ad61c040f697d85ea72e94c81e281e4aa1))

- **tests**: Give each REST test its own list of uploads under way
  ([#871](https://github.com/Krande/adapy/pull/871),
  [`baada4a`](https://github.com/Krande/adapy/commit/baada4a9ed9ddf96f9c6b42c0c1d4f2e197ccce1))

- **tests**: Listen for the file picker before the key that opens it
  ([#858](https://github.com/Krande/adapy/pull/858),
  [`ddc82cf`](https://github.com/Krande/adapy/commit/ddc82cf5e8e97e1189fc0203bf8f5a27a5c594f4))

### Features

- **fea**: Add accelerations per node and of a turning body to the balance of a static case
  ([#843](https://github.com/Krande/adapy/pull/843),
  [`9c27dd3`](https://github.com/Krande/adapy/commit/9c27dd3b4c6c48584ca1736d75e94c9596f55485))

- **rest**: Attach a feedback report's console lines and trace to its issue
  ([#873](https://github.com/Krande/adapy/pull/873),
  [`3d9aae6`](https://github.com/Krande/adapy/commit/3d9aae603127e606a71758ab5fa74428031c771c))

- **rest**: Only an administrator or its uploader replaces a stored file
  ([#819](https://github.com/Krande/adapy/pull/819),
  [`b8c28e2`](https://github.com/Krande/adapy/commit/b8c28e2012af459bce955198b70bfa30a467ed5c))

- **step**: Use streaming AP242 writer by default in Part.to_stp
  ([#884](https://github.com/Krande/adapy/pull/884),
  [`a256f8f`](https://github.com/Krande/adapy/commit/a256f8f50c2d54b2e1e601b0b57325ac2d64d7b3))

- **viewer**: Record the viewer in every feedback category
  ([#869](https://github.com/Krande/adapy/pull/869),
  [`623554b`](https://github.com/Krande/adapy/commit/623554b145496faa291f9a14f98c40e9551c6390))

- **viewer**: Share a model with a feedback report, and open it as an administrator
  ([#861](https://github.com/Krande/adapy/pull/861),
  [`dbd0b15`](https://github.com/Krande/adapy/commit/dbd0b15e385017db44fe46311ce868aecb32e20c))


## v0.218.0 (2027-01-01)

### Bug Fixes

- **ifc**: Read angle and asymmetric I profiles and keep unequal flanges
  ([#848](https://github.com/Krande/adapy/pull/848),
  [`20ef531`](https://github.com/Krande/adapy/commit/20ef531b7110be78be253498eae8889a5775fda0))

- **ifc**: Read IFC files a third faster, and write Code_Aster decks faster, with the same results
  ([#864](https://github.com/Krande/adapy/pull/864),
  [`5416045`](https://github.com/Krande/adapy/commit/54160451ec4e46c04a300608eb9b5625e7973269))

### Chores

- Rebuild the viewer bundle
  ([`9a538aa`](https://github.com/Krande/adapy/commit/9a538aa85b46ad64dda2e5605a1e233aefe94257))

### Features

- **viewer**: Choose edge smoothing in the WebGPU view: off, when still or always
  ([#833](https://github.com/Krande/adapy/pull/833),
  [`6674c0a`](https://github.com/Krande/adapy/commit/6674c0abe495a36e4a7bc92a21f695edd9fedef4))

- **viewer**: One Storage button in the Minimal layout
  ([#851](https://github.com/Krande/adapy/pull/851),
  [`0d537d3`](https://github.com/Krande/adapy/commit/0d537d33124c6e9ad641a138e4d320437996f8b8))

- **viewer**: Say which way is up in a stored GLB ([#868](https://github.com/Krande/adapy/pull/868),
  [`e99a175`](https://github.com/Krande/adapy/commit/e99a1751ef61247143a9d8f156ee87d594ee9576))

- **viewer**: The Minimal layout's opening card can be closed
  ([#850](https://github.com/Krande/adapy/pull/850),
  [`1453dac`](https://github.com/Krande/adapy/commit/1453dac407967631b3d84a9e315b79dd7405def3))


## v0.217.0 (2026-12-31)

### Bug Fixes

- Star import, SQL parameters, launcher start and hashes under FIPS
  ([#795](https://github.com/Krande/adapy/pull/795),
  [`b65b879`](https://github.com/Krande/adapy/commit/b65b8794bedd090b9614226713a08a9e0a33f6cc))

- **cad**: Build outlines and draw edge-only bodies without pythonocc
  ([#785](https://github.com/Krande/adapy/pull/785),
  [`2f7288c`](https://github.com/Krande/adapy/commit/2f7288c8abbd1e723bd08ffa77e760631f10071a))

- **cad**: Cut round holes right, keep names in STEP, and write placed bodies
  ([#770](https://github.com/Krande/adapy/pull/770),
  [`cae591b`](https://github.com/Krande/adapy/commit/cae591bcf5b172417dbd49096b1261ec1e1f584d))

- **cad**: Stop with one clear error when there is no CAD kernel
  ([#790](https://github.com/Krande/adapy/pull/790),
  [`650ca44`](https://github.com/Krande/adapy/commit/650ca4487270bd580e9ee552e1555aef5fbdc1da))

- **cad**: Treat an empty ADAPY_CAD_BACKEND as not set, and name the cause of a wrong backend
  ([#789](https://github.com/Krande/adapy/pull/789),
  [`cf05341`](https://github.com/Krande/adapy/commit/cf05341460555cd7fe0f2723056ccaacd713dd77))

- **core**: Rebuild the solid of a changed beam or plate, and convert its sections
  ([#773](https://github.com/Krande/adapy/pull/773),
  [`5eb177a`](https://github.com/Krande/adapy/commit/5eb177a226f185faf17ff7c184903ccf18590c7c))

- **deps**: Take ada-cpp 0.63.1, and keep round faces from IFC to STEP
  ([#818](https://github.com/Krande/adapy/pull/818),
  [`f9783c2`](https://github.com/Krande/adapy/commit/f9783c2523fd2ed72b988e7021d617af848a8335))

- **docs**: The report's exports share nothing they write
  ([#781](https://github.com/Krande/adapy/pull/781),
  [`79c4307`](https://github.com/Krande/adapy/commit/79c43079ba1acf8fac8909ee68b0b674201c48ce))

- **fem**: Keep beam offsets of a Sesam mesh, and convert large .SIN files faster
  ([#838](https://github.com/Krande/adapy/pull/838),
  [`86f7e2b`](https://github.com/Krande/adapy/commit/86f7e2bc18683328ef5784e898e854a0561c01a3))

- **geom**: Find the nearest point of a B-spline surface without trying every sample
  ([#805](https://github.com/Krande/adapy/pull/805),
  [`7e1e348`](https://github.com/Krande/adapy/commit/7e1e348720ed9834f06f79daf2274f14616c3ea0))

- **geom**: Find the nearest point of a B-spline with a few evaluations instead of a hundred
  ([#791](https://github.com/Krande/adapy/pull/791),
  [`04e42ff`](https://github.com/Krande/adapy/commit/04e42ff7a092a9c60bf148dc119f6d74e673398b))

- **gxml**: Read a Genie XML without writing a .sat beside it
  ([#804](https://github.com/Krande/adapy/pull/804),
  [`877957c`](https://github.com/Krande/adapy/commit/877957c1e393a5d744356ad302ea6deba798f255))

- **gxml**: Write curved and swept beams, and offsets along them, as they are
  ([#787](https://github.com/Krande/adapy/pull/787),
  [`131f3b1`](https://github.com/Krande/adapy/commit/131f3b1c1aca13eb9b459d781f98606a85a245d1))

- **ifc**: Cut an element's openings where the file has them, and keep round ones round
  ([#826](https://github.com/Krande/adapy/pull/826),
  [`9e1b9b4`](https://github.com/Krande/adapy/commit/9e1b9b48b69037cfb7cc71637bde8fd30a33363c))

- **ifc**: Read a wall of another program by its body, and keep a body's boolean operations
  ([#829](https://github.com/Krande/adapy/pull/829),
  [`0ea0a41`](https://github.com/Krande/adapy/commit/0ea0a41adde23ae93b30a94b7d4cc94a67ac70a9))

- **ifc**: Read sections and B-rep bodies in the model's unit, and keep objects whose colour has no
  transparency ([#762](https://github.com/Krande/adapy/pull/762),
  [`6895e51`](https://github.com/Krande/adapy/commit/6895e5119ca5567b5712c4de98bd61d39999643b))

- **ifc**: Right size, count and edges from the Python STEP to IFC writer
  ([#767](https://github.com/Krande/adapy/pull/767),
  [`9a63ed4`](https://github.com/Krande/adapy/commit/9a63ed49aa5f9a135e6367f28515c8aef125d16b))

- **ifc**: Write the members of a mirrored part where they are
  ([#809](https://github.com/Krande/adapy/pull/809),
  [`db392cf`](https://github.com/Krande/adapy/commit/db392cf30693a79b4bcc1ac040892cf5ba06621a))

- **parity**: Count the plates and beams of Genie models alike in every format
  ([#794](https://github.com/Krande/adapy/pull/794),
  [`cddd7f4`](https://github.com/Krande/adapy/commit/cddd7f42e6da5ac731e657eba89cceffe8cb9e59))

- **rest**: Build an asset one way with and without a queue, and let force build it again
  ([#822](https://github.com/Krande/adapy/pull/822),
  [`448d2d6`](https://github.com/Krande/adapy/commit/448d2d67383b88fe37eccd952809ac0b9c7c1bba))

- **sat**: Connect a plate that stands on a B-spline plate
  ([#786](https://github.com/Krande/adapy/pull/786),
  [`ee4c11a`](https://github.com/Krande/adapy/commit/ee4c11aa375fadefbd22dab9926777b534441292))

- **sat**: Share the line where a plate stands on the middle of another
  ([#783](https://github.com/Krande/adapy/pull/783),
  [`98af0b0`](https://github.com/Krande/adapy/commit/98af0b045f480b4efd4f8970f305830147c7da73))

- **step**: Keep surfaces, places, units and names from STEP to STEP
  ([#834](https://github.com/Krande/adapy/pull/834),
  [`c7a8cf8`](https://github.com/Krande/adapy/commit/c7a8cf8b9401ef5a8cabf1095a1460cb5bff37a6))

- **step**: Keep the native STEP to IFC result when only faces without area were left out
  ([#812](https://github.com/Krande/adapy/pull/812),
  [`6681604`](https://github.com/Krande/adapy/commit/6681604dda305cbfdf7eaf2701d3dc2203d4bac8))

- **step**: Keep the volume of a beam with a rounded bend
  ([#806](https://github.com/Krande/adapy/pull/806),
  [`0ac947f`](https://github.com/Krande/adapy/commit/0ac947f7efa370336932986498bae197571e43a0))

- **step**: Never store an IFC to STEP result without readable solids
  ([#807](https://github.com/Krande/adapy/pull/807),
  [`fb6f288`](https://github.com/Krande/adapy/commit/fb6f288f2a2367d1af291ff8ec124a7293cd1f95))

- **step**: Read B-splines with implied knots right on every default route
  ([#793](https://github.com/Krande/adapy/pull/793),
  [`7ae8cdb`](https://github.com/Krande/adapy/commit/7ae8cdbea263870cf24dfd97b0594d0bc865d6e5))

- **step**: Write a plate whose outline has a slit or a curved fin as a solid
  ([#760](https://github.com/Krande/adapy/pull/760),
  [`c4dd211`](https://github.com/Krande/adapy/commit/c4dd211a2d59e8d858f1fd37c246d0d6e478108f))

- **step**: Write members in a rotated or mirrored part, cones and swept bends right
  ([#799](https://github.com/Krande/adapy/pull/799),
  [`3092325`](https://github.com/Krande/adapy/commit/3092325438cc5cef75e0ab18a70a2e483701234e))

- **step**: Write or report every body of a STEP file that is converted to STEP
  ([#827](https://github.com/Krande/adapy/pull/827),
  [`b88d86f`](https://github.com/Krande/adapy/commit/b88d86fa9547a589871352932d9d945dc767de47))

- **storage**: Convert again when a file was replaced under the same name
  ([#801](https://github.com/Krande/adapy/pull/801),
  [`3160f5a`](https://github.com/Krande/adapy/commit/3160f5a7376e111dd9b527a092a319397b69e836))

- **viewer**: Capture the view in the Feedback panel whichever renderer draws it
  ([#796](https://github.com/Krande/adapy/pull/796),
  [`4a4b41e`](https://github.com/Krande/adapy/commit/4a4b41e9bc958b608835f4f871eb5a1afa4cdfbd))

- **viewer**: Links, restore, load errors and fallback on the WebGPU viewport
  ([#765](https://github.com/Krande/adapy/pull/765),
  [`a8429bb`](https://github.com/Krande/adapy/commit/a8429bb2ddf7a2a198f9de958131c82883b72b23))

- **viewer**: Offer section planes whatever model is on screen
  ([#814](https://github.com/Krande/adapy/pull/814),
  [`4126189`](https://github.com/Krande/adapy/commit/412618917ed3d0f0e2dd005b859a461ada23b107))

- **viewer**: Open large models without computing normals nobody reads
  ([#842](https://github.com/Krande/adapy/pull/842),
  [`a06844b`](https://github.com/Krande/adapy/commit/a06844bd4ad579c46577e0182754874c68471435))

- **viewer**: Repair the three.js embed build, and build it in CI
  ([#820](https://github.com/Krande/adapy/pull/820),
  [`f5c516c`](https://github.com/Krande/adapy/commit/f5c516cf04589b05355c011725dd95ccc036dd04))

- **viewer**: The WebGPU view outlines selected result elements and moving parts
  ([#837](https://github.com/Krande/adapy/pull/837),
  [`ba1321e`](https://github.com/Krande/adapy/commit/ba1321e2bf24db69be3ccd056d44eab632db332c))

### Chores

- Rebuild the viewer bundle
  ([`29c7e10`](https://github.com/Krande/adapy/commit/29c7e10cd43f2b6a33047b04ea874da20e3ef27a))

- Rebuild the viewer bundle
  ([`1eb62a5`](https://github.com/Krande/adapy/commit/1eb62a57442edeae0d0953a0754ba0e03de460ce))

- Rebuild the viewer bundle
  ([`e7bba43`](https://github.com/Krande/adapy/commit/e7bba435439d188c1de5ff92d5f29f282d99563d))

- Rebuild the viewer bundle
  ([`8e26af8`](https://github.com/Krande/adapy/commit/8e26af84d70efd0b5c1f547245e9f0c0ea08aa3a))

- Rebuild the viewer bundle
  ([`f269a29`](https://github.com/Krande/adapy/commit/f269a2978647f343b6d92318c452201923e438fd))

- Rebuild the viewer bundle
  ([`c20bcc5`](https://github.com/Krande/adapy/commit/c20bcc59ca9fd59a52eced9a3a286701cc8f410b))

- Rebuild the viewer bundle
  ([`f76dfde`](https://github.com/Krande/adapy/commit/f76dfdef86ee68d3c01365d5733b89a5e8f8f1f4))

- Rebuild the viewer bundle
  ([`21fdc13`](https://github.com/Krande/adapy/commit/21fdc137de8f4b1e582608d029fa8e67b62403a3))

- Rebuild the viewer bundle
  ([`0fba787`](https://github.com/Krande/adapy/commit/0fba787143b3db881bf6d9e73d28a77abea7fc13))

- Rebuild the viewer bundle
  ([`b60dd0b`](https://github.com/Krande/adapy/commit/b60dd0b9c9ebe63cb78b8dbd7a26d9f0d2947e8a))

- Rebuild the viewer bundle
  ([`b3d3a18`](https://github.com/Krande/adapy/commit/b3d3a18e3087aeb46f205b3b4b35ac5b3ed76afb))

- Rebuild the viewer bundle
  ([`57dec6c`](https://github.com/Krande/adapy/commit/57dec6c5e65dcd8d33c3b3a628e6bfdc006c2d1e))

- Rebuild the viewer bundle
  ([`520008e`](https://github.com/Krande/adapy/commit/520008e3d21d80a17e41d4051f690404696ac750))

- Rebuild the viewer bundle
  ([`c287480`](https://github.com/Krande/adapy/commit/c2874805340b390569261cc8dce793dc70805ba6))

- Rebuild the viewer bundle
  ([`7c64fbf`](https://github.com/Krande/adapy/commit/7c64fbf68d00475c21b2183e75f1b4be46e98a8f))

- Rebuild the viewer bundle
  ([`e6c8dae`](https://github.com/Krande/adapy/commit/e6c8dae62647f9ae2c415bcde9708cdd00231272))

- Rebuild the viewer bundle
  ([`5a50c36`](https://github.com/Krande/adapy/commit/5a50c36c3c9fc0d19e352e26d57f40c92bb84541))

- Rebuild the viewer bundle
  ([`f34173b`](https://github.com/Krande/adapy/commit/f34173bc8076cf26ccced118c4c707c41e47ca91))

- Rebuild the viewer bundle
  ([`e16f143`](https://github.com/Krande/adapy/commit/e16f14384c506d87f885ea08a91437f7cf7bd1aa))

- Rebuild the viewer bundle
  ([`857f62b`](https://github.com/Krande/adapy/commit/857f62b61f1ba7c5b72b0bda53c0614cbd098fd4))

- **cad**: Mesh shapes for the visualisation through the CAD layer
  ([#841](https://github.com/Krande/adapy/pull/841),
  [`b691143`](https://github.com/Krande/adapy/commit/b691143458892e1a942d48f854a86c0c799efa6b))

- **ci**: Build the conda package check with the pinned ada-cpp
  ([#828](https://github.com/Krande/adapy/pull/828),
  [`bcf8d2b`](https://github.com/Krande/adapy/commit/bcf8d2b287c68f0bdd405815d1798fdf9b741acb))

- **ci**: Let the runner fill in the release watch's summary file
  ([#803](https://github.com/Krande/adapy/pull/803),
  [`6aa1f3e`](https://github.com/Krande/adapy/commit/6aa1f3ea091dfea9f8091d4a9ffbb870c837ccb3))

- **ci**: Run a pull request job only when something it reads changed
  ([#788](https://github.com/Krande/adapy/pull/788),
  [`3492171`](https://github.com/Krande/adapy/commit/34921711ecb67281312d382409469dad9b75be8b))

- **ci**: Run only the changed tests when nothing else can matter to the conda package
  ([#831](https://github.com/Krande/adapy/pull/831),
  [`9369361`](https://github.com/Krande/adapy/commit/9369361a9dbd0599db3bb7dc3b9b4c8b15c1cba6))

- **docs**: One file from upload to the picture on the screen, step by step
  ([#797](https://github.com/Krande/adapy/pull/797),
  [`027db9c`](https://github.com/Krande/adapy/commit/027db9c3b53de938f5854d798ec0b5c250f82470))

- **rest**: Split db/attribute_index.py into a package of modules
  ([#771](https://github.com/Krande/adapy/pull/771),
  [`ac8a371`](https://github.com/Krande/adapy/commit/ac8a371e3ea6e9c4b4c248cce4a57f86a1ea48bb))

- **tests**: Count the kernel imports of doc.py and the beam meshes, and the three.js imports
  outside the viewport ([#840](https://github.com/Krande/adapy/pull/840),
  [`d8bb180`](https://github.com/Krande/adapy/commit/d8bb180b15a8ca2c4be47745e2b48bb209ede0ec))

- **tests**: Read the first overview before the second one replaces it
  ([#782](https://github.com/Krande/adapy/pull/782),
  [`2763a15`](https://github.com/Krande/adapy/commit/2763a15e34e281d652b4a55848709d1905f6f352))

- **tests**: Say in a failed browser test whether the WebGL context was lost
  ([#798](https://github.com/Krande/adapy/pull/798),
  [`797aadc`](https://github.com/Krande/adapy/commit/797aadc431f42311827ba7ecb345313dc810c83b))

- **tests**: Two tests no longer depend on the clock or on a background task
  ([#784](https://github.com/Krande/adapy/pull/784),
  [`af083c3`](https://github.com/Krande/adapy/commit/af083c3aea6f60e4b69941df48e43bf487e106d2))

### Features

- **audit**: Read STEP results of IFC sources back and compare their solids
  ([#824](https://github.com/Krande/adapy/pull/824),
  [`f69dc75`](https://github.com/Krande/adapy/commit/f69dc757340e1686e21dc194708b1dfdf28a7c50))

- **fea**: Add the forces of springs to ground to the balance of a static case
  ([#830](https://github.com/Krande/adapy/pull/830),
  [`657d6c4`](https://github.com/Krande/adapy/commit/657d6c4b2db07bbac13cf3fee564711b7f3ec594))

- **fea**: Bake the masses, loads and reactions of static cases
  ([#821](https://github.com/Krande/adapy/pull/821),
  [`8fa2e1a`](https://github.com/Krande/adapy/commit/8fa2e1a4a6c1f325ad693f92ceb7a106cb3e2bdd))

- **rest**: Share copies of a report's models with the administrators
  ([#808](https://github.com/Krande/adapy/pull/808),
  [`52bae7a`](https://github.com/Krande/adapy/commit/52bae7aa07ac17be97df7d5d62d741a57b964ba2))

- **viewer**: A feedback report names its models and view, and an admin opens them again
  ([#802](https://github.com/Krande/adapy/pull/802),
  [`672e1e8`](https://github.com/Krande/adapy/commit/672e1e8b6ebdb7209d828db8460709eb3453198d))

- **viewer**: A Minimal layout with a tool rail, as a choice in Options
  ([#766](https://github.com/Krande/adapy/pull/766),
  [`ebe3c12`](https://github.com/Krande/adapy/commit/ebe3c1274552790b486113ff1cfddb8bb2a64c96))

- **viewer**: A report names the renderer and the graphics card in use
  ([#800](https://github.com/Krande/adapy/pull/800),
  [`2e93811`](https://github.com/Krande/adapy/commit/2e93811c9569f8c17045eef0cb67b993ac71c274))

- **viewer**: Commit the built viewer to main only when a release follows
  ([#839](https://github.com/Krande/adapy/pull/839),
  [`6c4af48`](https://github.com/Krande/adapy/commit/6c4af4849900092b55c7e2c6a90ab94b1aaddc82))

- **viewer**: Links that keep the open file, a gallery walk by touch, and one name per panel
  ([#772](https://github.com/Krande/adapy/pull/772),
  [`c0e2275`](https://github.com/Krande/adapy/commit/c0e2275b05a7c88167289acd4c82da988e7580cc))

- **viewer**: Load every model under a storage folder in one bulk load
  ([#849](https://github.com/Krande/adapy/pull/849),
  [`63b0d3c`](https://github.com/Krande/adapy/commit/63b0d3cd536943f94fed0cf568fccc3fadaf5ced))

- **viewer**: Measure what the open model costs to draw with either renderer
  ([#823](https://github.com/Krande/adapy/pull/823),
  [`a2c16e7`](https://github.com/Krande/adapy/commit/a2c16e70576f71557c4cbf69bc7c7346815191ea))

- **viewer**: One Appearance page with every setting that changes the picture
  ([#780](https://github.com/Krande/adapy/pull/780),
  [`850aaf5`](https://github.com/Krande/adapy/commit/850aaf58a4524ffa08070b46d9a6f7afb2dcbe06))

- **viewer**: Open to the first picture sooner, with less memory
  ([#815](https://github.com/Krande/adapy/pull/815),
  [`5aaf517`](https://github.com/Krande/adapy/commit/5aaf517ab60bdfc1d6a184207ed20bc856ed605f))

- **viewer**: Pick the user interface from the top bar and the tool rail, and capture the whole
  window for feedback ([#835](https://github.com/Krande/adapy/pull/835),
  [`d557c80`](https://github.com/Krande/adapy/commit/d557c80ae9b00c6a8dab73b87047d271b182919b))

- **viewer**: Show the weight and centre of gravity on each side of a section plane
  ([#832](https://github.com/Krande/adapy/pull/832),
  [`98b0612`](https://github.com/Krande/adapy/commit/98b061268a795981993ece04534d1d0c404d7d99))

- **visit**: Write a GLB's object hierarchy in half the memory
  ([#810](https://github.com/Krande/adapy/pull/810),
  [`3c4565a`](https://github.com/Krande/adapy/commit/3c4565a9b3ff42b13543ccb15cd0ead2268ad50e))


## v0.216.5 (2026-12-26)

### Bug Fixes

- **viewer**: No sign-in loop in a tab that remembers its scope
  ([#779](https://github.com/Krande/adapy/pull/779),
  [`2fe84b1`](https://github.com/Krande/adapy/commit/2fe84b1daa874c2df20c0d4170f31690682e9cd8))

### Chores

- Rebuild the viewer bundle
  ([`a3e803b`](https://github.com/Krande/adapy/commit/a3e803b6b5b738d4df31c7d890f40c6d81768bac))

- Remove the benchmarks folder ([#778](https://github.com/Krande/adapy/pull/778),
  [`32318b7`](https://github.com/Krande/adapy/commit/32318b7c179c694f4bb20b40bdd8417d42dad922))


## v0.216.4 (2026-12-25)

### Bug Fixes

- Build, read, mesh and check large models faster ([#777](https://github.com/Krande/adapy/pull/777),
  [`a6d1cf4`](https://github.com/Krande/adapy/commit/a6d1cf4f4437d916a2843fe33efa8dbfcd59f8a3))

### Chores

- Rebuild the viewer bundle
  ([`55fca09`](https://github.com/Krande/adapy/commit/55fca09d344525bfbaa5d1bc62bfc52df619989e))

### Features

- **viewer**: A brighter selection colour and an outline that shows through other parts
  ([#761](https://github.com/Krande/adapy/pull/761),
  [`f760169`](https://github.com/Krande/adapy/commit/f76016921fb2a5bc8caf0d4be0ab017fb05daaf8))


## v0.216.3 (2026-12-25)

### Bug Fixes

- **gxml**: Keep beam offsets, ring frames, fillets and cones as GeniE has them
  ([#775](https://github.com/Krande/adapy/pull/775),
  [`6392138`](https://github.com/Krande/adapy/commit/639213832a561908c9e8a247ca9805bf04cac2c8))


## v0.216.2 (2026-12-25)

### Bug Fixes

- **assets**: Keep reading published trees within one memory budget
  ([#744](https://github.com/Krande/adapy/pull/744),
  [`2463d78`](https://github.com/Krande/adapy/commit/2463d7897deb0e5330d1add63e3da4e2274b618a))

- **assets**: Make the overview of a collection when it is published, not when it is first read
  ([#752](https://github.com/Krande/adapy/pull/752),
  [`52ecba3`](https://github.com/Krande/adapy/commit/52ecba3afab1f820468e9ddd1034ca5d06f5b141))

- **clash**: Read the members' meshes once per contact check of a GLB
  ([#763](https://github.com/Krande/adapy/pull/763),
  [`3ceb2be`](https://github.com/Krande/adapy/commit/3ceb2bea2d277f86a940d40ed0f649a5aeb71faf))

- **core**: Create random GUIDs when they are asked for, not 25,000 at import
  ([#759](https://github.com/Krande/adapy/pull/759),
  [`ffbe454`](https://github.com/Krande/adapy/commit/ffbe4546d176220fade63bbe88f3f6fec9cb2a53))

- **gxml**: Place T sections with the flange down at the offset the file states
  ([#758](https://github.com/Krande/adapy/pull/758),
  [`cc39341`](https://github.com/Krande/adapy/commit/cc39341734fca159af04a7b4bf97c1a18b191eab))

- **gxml**: Read large Genie files with 30-45 % less memory, and .gnx faster
  ([#737](https://github.com/Krande/adapy/pull/737),
  [`d0ff932`](https://github.com/Krande/adapy/commit/d0ff93289108a6f9c55ed50aa90b560056687fdd))

- **gxml**: Read the curve offset of beams in several segments at every segment end
  ([#740](https://github.com/Krande/adapy/pull/740),
  [`3f7aca8`](https://github.com/Krande/adapy/commit/3f7aca849363b09f9208f8e43e9902f210494030))

- **ifc**: Keep revolved beams in place when their arc is not about +Z
  ([#757](https://github.com/Krande/adapy/pull/757),
  [`596b4a4`](https://github.com/Krande/adapy/commit/596b4a47ccca6a6437b31595818a116e54cc277e))

- **sat**: Share every edge plates meet on, curved, cut or flat
  ([#774](https://github.com/Krande/adapy/pull/774),
  [`f889e14`](https://github.com/Krande/adapy/commit/f889e14710320ceea7c37e7367dbe0a693ee88dc))

- **step**: Write swept, revolved and cut solids as exact solids, and name what is left out
  ([#751](https://github.com/Krande/adapy/pull/751),
  [`0ed30b0`](https://github.com/Krande/adapy/commit/0ed30b01d7ee232f1a82baa6bbc64c8900d26637))

- **viewer**: Draw weld symbols from the weld type
  ([#754](https://github.com/Krande/adapy/pull/754),
  [`0ebd004`](https://github.com/Krande/adapy/commit/0ebd0048dcb9ff4283b2e3343026da779a64fc6f))

- **viewer**: Load models from Sources straight from the storage
  ([#748](https://github.com/Krande/adapy/pull/748),
  [`824da61`](https://github.com/Krande/adapy/commit/824da618f1e0357b347c430d4b398cb0bb42e89c))

- **viewer**: One scroll area and visible fields in the Feedback dialog
  ([#746](https://github.com/Krande/adapy/pull/746),
  [`c6728f6`](https://github.com/Krande/adapy/commit/c6728f6ca27dd0a4c2f57b51773b88e1fdd6693c))

- **wasm**: Give every browser conversion run a temporary folder of its own
  ([#742](https://github.com/Krande/adapy/pull/742),
  [`611b135`](https://github.com/Krande/adapy/commit/611b13576d3ad9866473889de7ca47b990fb760b))

### Chores

- Rebuild the viewer bundle
  ([`dfd59b5`](https://github.com/Krande/adapy/commit/dfd59b5314cef85078976d096fe474c420df9695))

- Rebuild the viewer bundle
  ([`1e32871`](https://github.com/Krande/adapy/commit/1e3287160a3bc171a7f58723657bd79e021f9363))

- Rebuild the viewer bundle
  ([`2904942`](https://github.com/Krande/adapy/commit/29049427bff05200c7fdf6dbfe15f4da520dfffc))

- Rebuild the viewer bundle
  ([`7a70601`](https://github.com/Krande/adapy/commit/7a7060130056443dba293497eae7162c05b98ae9))

- Rebuild the viewer bundle
  ([`3ce36fa`](https://github.com/Krande/adapy/commit/3ce36faf8ed272088380f4ba3d36adb38b1cc21b))

- Rebuild the viewer bundle
  ([`53905c7`](https://github.com/Krande/adapy/commit/53905c719c892441a36f099b6516f73027fee106))

- **ci**: Rebuild the viewer bundle on main, and keep it out of pull requests
  ([#750](https://github.com/Krande/adapy/pull/750),
  [`c911b5f`](https://github.com/Krande/adapy/commit/c911b5fdfd4a141225bfaacda0e58f27ca927bc0))

- **tests**: Hold the download back until the bake asks for a range
  ([#745](https://github.com/Krande/adapy/pull/745),
  [`342477f`](https://github.com/Krande/adapy/commit/342477f6c5ec79d5626210b3c35958f362887f7e))

- **tests**: Keep test runs under 3 GiB, and add a memory-capped runner
  ([#753](https://github.com/Krande/adapy/pull/753),
  [`06f6d81`](https://github.com/Krande/adapy/commit/06f6d81463732740aa40a1f6349e99ede3179c80))

- **tests**: Name the test when a forked child hangs, and let the run end
  ([#749](https://github.com/Krande/adapy/pull/749),
  [`fe677e8`](https://github.com/Krande/adapy/commit/fe677e8704432fef9400901a181c227fd3fed274))

### Features

- **hexpipe**: Welds as input, and members that survive a STEP round trip
  ([#755](https://github.com/Krande/adapy/pull/755),
  [`9fb3687`](https://github.com/Krande/adapy/commit/9fb368768a56b7c8f378691c72bfe39fda7520b0))

- **viewer**: A shorter Feedback form that keeps its draft
  ([#756](https://github.com/Krande/adapy/pull/756),
  [`66f336c`](https://github.com/Krande/adapy/commit/66f336c3cd9d6ad72a06d7a8fed070e7a6e4cb31))

- **viewer**: Duplicating a space brings its equipment, openings and plugin rows, and Show toggles
  for every kind ([#738](https://github.com/Krande/adapy/pull/738),
  [`2cb3162`](https://github.com/Krande/adapy/commit/2cb3162287117e7434316eb0e8a403971972fe60))

- **viewer-api**: Record server errors and server deaths, and report each once
  ([#747](https://github.com/Krande/adapy/pull/747),
  [`dd12e75`](https://github.com/Krande/adapy/commit/dd12e75f3963ada8408d852699f695c84889b016))


## v0.216.1 (2026-12-23)

### Bug Fixes

- **abaqus**: An empty section adds no empty line to the bundled deck
  ([#741](https://github.com/Krande/adapy/pull/741),
  [`2187e02`](https://github.com/Krande/adapy/commit/2187e021ad64e568759ef5e7ab52a157402d9c03))

### Chores

- **ci**: Build the viewer bundle once per run and share it
  ([#736](https://github.com/Krande/adapy/pull/736),
  [`c253e23`](https://github.com/Krande/adapy/commit/c253e23afe8069cdc99f3b6e83e5f5be55766e93))


## v0.216.0 (2026-12-23)

### Bug Fixes

- **assets**: Disable Load project models when nothing is published
  ([#732](https://github.com/Krande/adapy/pull/732),
  [`7c4262e`](https://github.com/Krande/adapy/commit/7c4262ede0b872eac00b34471ad7a9b335977903))

- **gxml**: Drop the mesh map and guide points after parsing, so large Genie files read with less
  memory ([#734](https://github.com/Krande/adapy/pull/734),
  [`7f38883`](https://github.com/Krande/adapy/commit/7f38883405767c00c06f544f7f16481ceec28987))

### Chores

- **ci**: Run macOS on pull requests only when needed, nightly on main and before a release
  ([#731](https://github.com/Krande/adapy/pull/731),
  [`1a60487`](https://github.com/Krande/adapy/commit/1a604872919d74da3a7455dd6a68e5a665163ab9))

- **tests**: Wait for the framed, resting view before browser tests compare pictures
  ([#733](https://github.com/Krande/adapy/pull/733),
  [`f0b2ee1`](https://github.com/Krande/adapy/commit/f0b2ee1aaeaba915ab4cd0cf8b3838f087183275))

### Features

- **viewer**: Load a saved group as one model, load its source model, download an opened selection
  ([#735](https://github.com/Krande/adapy/pull/735),
  [`5e29cb2`](https://github.com/Krande/adapy/commit/5e29cb27838ebf153a91dfe15d037d8ae59272f5))


## v0.215.0 (2026-12-22)

### Chores

- **ci**: Let a replaced test run end at once ([#729](https://github.com/Krande/adapy/pull/729),
  [`b0fd2de`](https://github.com/Krande/adapy/commit/b0fd2de091699f08b6a55b2e2c6e7305819b77ab))

### Features

- **viewer**: Create the mesh of a partitioned selection from the Hex mesh pane
  ([#730](https://github.com/Krande/adapy/pull/730),
  [`2d9e2b0`](https://github.com/Krande/adapy/commit/2d9e2b063fdb035a874ca89dfa4342772d5c7a57))


## v0.214.0 (2026-12-22)

### Bug Fixes

- **fem**: Do not mesh the solid body of an equipment with a simplified representation
  ([#719](https://github.com/Krande/adapy/pull/719),
  [`2d69f00`](https://github.com/Krande/adapy/commit/2d69f00fa1ae7ce6889d756e68063baff69c619d))

- **hexpipe**: Join the faces and edges booleans leave split, wherever the model lies
  ([#727](https://github.com/Krande/adapy/pull/727),
  [`7725305`](https://github.com/Krande/adapy/commit/7725305cb51b767dfd35e6c3dded97ee9252ba6c))

- **sat**: Split curved plates along their beams with ada-cpp too
  ([#728](https://github.com/Krande/adapy/pull/728),
  [`2c17cbf`](https://github.com/Krande/adapy/commit/2c17cbf2379d9cbee3bdbeab830c8eaec2d47bfe))

### Chores

- **ci**: Faster pull request checks: conda package, installs, driver, docs image
  ([#726](https://github.com/Krande/adapy/pull/726),
  [`eaec98c`](https://github.com/Krande/adapy/commit/eaec98c94ca2b8b0773388f252a3a6cabd2e7486))

### Features

- **assets**: Load a collection's published models in one step, with a provider open order
  ([#715](https://github.com/Krande/adapy/pull/715),
  [`adbe43e`](https://github.com/Krande/adapy/commit/adbe43ed806053960b1adb5f0cd353fda493f2c2))


## v0.213.0 (2026-12-22)

### Features

- **partition**: A selection's plates partition as plates with their true arcs; plate areas count
  fillets ([#725](https://github.com/Krande/adapy/pull/725),
  [`6abee1b`](https://github.com/Krande/adapy/commit/6abee1bccefd1ba33c6355989e534c86e0bee6c0))


## v0.212.2 (2026-12-22)

### Bug Fixes

- **viewer**: Open in FEA Studio opens Partition at once and reads mesh-only models through another
  provider; the ground grid lies under the main model
  ([#722](https://github.com/Krande/adapy/pull/722),
  [`0dc09c3`](https://github.com/Krande/adapy/commit/0dc09c36706bcf9ae954c27a87a6c44862cf83cc))

### Chores

- **ci**: Run the solver and REST tests four at a time, and build the docs once per pull request
  ([#723](https://github.com/Krande/adapy/pull/723),
  [`6da3af3`](https://github.com/Krande/adapy/commit/6da3af3362e16c46cd00360744f31e2a3af65bae))

- **deps**: Pin Playwright to 1.66.1 ([#720](https://github.com/Krande/adapy/pull/720),
  [`cc0d0f9`](https://github.com/Krande/adapy/commit/cc0d0f9af37c3efa70a4a735fb351ffd85d94a18))


## v0.212.1 (2026-12-22)

### Bug Fixes

- **gxml**: Curved-plate imprint errors surface, header stamped with the write time, straight split
  support curves read, browser wheel versioned ([#714](https://github.com/Krande/adapy/pull/714),
  [`4200e03`](https://github.com/Krande/adapy/commit/4200e03798b9cf41ebf5f9e60debc26853c1ca0a))


## v0.212.0 (2026-12-21)

### Bug Fixes

- **rest**: Find an audit issue by the fingerprint in its body, not by a label
  ([#709](https://github.com/Krande/adapy/pull/709),
  [`43a838b`](https://github.com/Krande/adapy/commit/43a838bd7a74ea37f2c87fb20132b7830e7104da))

- **sat**: Find the nearest weld vertex through a grid, so Genie XML and .gnx writes with curved
  plates no longer scan every vertex per beam end ([#712](https://github.com/Krande/adapy/pull/712),
  [`a699a2c`](https://github.com/Krande/adapy/commit/a699a2cb23d658877ccd5befbe7bcdfa5a739386))

### Chores

- Remove the CI benchmark and profiling-history setup
  ([#711](https://github.com/Krande/adapy/pull/711),
  [`ee0b507`](https://github.com/Krande/adapy/commit/ee0b507788a1c2d9063e12107a0ea479c613b948))

### Features

- Faster native GLB export with a per-export mass cache and an NGEOM blob cache, and per-mode
  topology view ([#710](https://github.com/Krande/adapy/pull/710),
  [`13f9338`](https://github.com/Krande/adapy/commit/13f93383c0c473e90652b3d15332e82342d0f94c))


## v0.211.2 (2026-12-20)

### Bug Fixes

- Native STEP reads account for every root, ada build uploads script artefacts, and four smaller
  fixes ([#704](https://github.com/Krande/adapy/pull/704),
  [`cd1ea5c`](https://github.com/Krande/adapy/commit/cd1ea5c6f1bb961639dec4d0208cc57858b26693))


## v0.211.1 (2026-12-20)

### Bug Fixes

- **rest**: Build each API route once in create_app
  ([#708](https://github.com/Krande/adapy/pull/708),
  [`1bbafe2`](https://github.com/Krande/adapy/commit/1bbafe2bf143f0656b22336d3474532f315b5735))

### Chores

- **ci**: Run the per-PR test leg in parallel with pytest-xdist
  ([#707](https://github.com/Krande/adapy/pull/707),
  [`2959c6e`](https://github.com/Krande/adapy/commit/2959c6e49ee0a3713ba7b4f94bb5c8caeb6bf59d))


## v0.211.0 (2026-12-19)

### Chores

- Remove the hybrid adacpp-webgpu render backend ([#705](https://github.com/Krande/adapy/pull/705),
  [`dc16b4b`](https://github.com/Krande/adapy/commit/dc16b4be4f3a0b1ead8829d2a7aa0872e8154170))

### Features

- **helm**: Worker pools take nodeSelector, tolerations and affinity
  ([#706](https://github.com/Krande/adapy/pull/706),
  [`85891ac`](https://github.com/Krande/adapy/commit/85891ac5a23a001f298e29abbbcea7f2b99098e5))


## v0.210.4 (2026-12-19)

### Bug Fixes

- Update vite and drop vulnerable frontend build dependencies, launch tools without a shell, widen
  the public bootstrap key filter ([#703](https://github.com/Krande/adapy/pull/703),
  [`8f1ec7a`](https://github.com/Krande/adapy/commit/8f1ec7abbf412075a74b09529a4b31fe4b578f38))


## v0.210.3 (2026-12-19)

### Bug Fixes

- **viewer**: Bulk loads as a pipeline, models prepared in workers for the WebGPU viewport, cheaper
  cached build claims ([#697](https://github.com/Krande/adapy/pull/697),
  [`a960a40`](https://github.com/Krande/adapy/commit/a960a40ad7fe03bd5a37a9f5d12d65043186bbba))

### Chores

- Remove the websocket runtime ([#696](https://github.com/Krande/adapy/pull/696),
  [`de4adfa`](https://github.com/Krande/adapy/commit/de4adfac111b24ba927917f46080d86ea988caf6))

- **tests**: Remove redundant Python tests and fold copies into parametrized tests
  ([#701](https://github.com/Krande/adapy/pull/701),
  [`4b93e61`](https://github.com/Krande/adapy/commit/4b93e614ab2f4a1b9ef298b25890390bed6c9a70))


## v0.210.2 (2026-12-18)

### Bug Fixes

- Job cancel on queue-less and contended servers, CAD/FEM/IFC edge cases, deprecated shims warn,
  dead modules removed ([#699](https://github.com/Krande/adapy/pull/699),
  [`cd2a044`](https://github.com/Krande/adapy/commit/cd2a0440aeb97a24c45fe57ee7ce6e272b7526a2))


## v0.210.1 (2026-12-18)

### Bug Fixes

- Confine output folders a page names to the local bridge's work root, and refuse unsafe storage
  keys ([#698](https://github.com/Krande/adapy/pull/698),
  [`39bdc2d`](https://github.com/Krande/adapy/commit/39bdc2d7252c33e825781365d62ccda33c057a85))


## v0.210.0 (2026-12-17)

### Features

- **hexpipe**: Fewer partition cells from cap imprint analysis, kink mitre and mesher fixes
  ([#695](https://github.com/Krande/adapy/pull/695),
  [`412a6d0`](https://github.com/Krande/adapy/commit/412a6d02de0fc532265af32a6b10e2d520fcdeb4))


## v0.209.2 (2026-12-17)

### Bug Fixes

- Local WebSocket server hardening, silent geometry drops, config and FEM edge cases
  ([#694](https://github.com/Krande/adapy/pull/694),
  [`2580ad4`](https://github.com/Krande/adapy/commit/2580ad4ca0c00c56226a2b6429eb41ad7a77edaf))


## v0.209.1 (2026-12-17)

### Bug Fixes

- **viewer**: Give Feedback a visible place in the classic UI
  ([#693](https://github.com/Krande/adapy/pull/693),
  [`6d672a3`](https://github.com/Krande/adapy/commit/6d672a37c123f1387d1faed25d33aa8592165675))


## v0.209.0 (2026-12-17)

### Chores

- Make the shellSwitchInPlace test wait for the lazy layout load instead of a fixed number of ticks
  ([#691](https://github.com/Krande/adapy/pull/691),
  [`4c6df48`](https://github.com/Krande/adapy/commit/4c6df48f779ded16f1794fa70ffa7a0f5cbcf196))

### Features

- **viewer**: Own-worker runtime facts in About, and Pyodide fallback when the own worker can't run
  an engine or plugin ([#692](https://github.com/Krande/adapy/pull/692),
  [`f356be5`](https://github.com/Krande/adapy/commit/f356be57333116971075bcf09c3a64d4621dd72e))


## v0.208.1 (2026-12-17)

### Bug Fixes

- **hexpipe**: Restore the sweep retry, cap seed and ladder cap work that #688 reverted
  ([#690](https://github.com/Krande/adapy/pull/690),
  [`a9f4f25`](https://github.com/Krande/adapy/commit/a9f4f25a13703ed1bfd29383206853c2ca280c7e))


## v0.208.0 (2026-12-17)

### Features

- Own-worker scope with worker-first defaults, a local worker leg for every operation, and show() on
  the local REST viewer ([#689](https://github.com/Krande/adapy/pull/689),
  [`5a48cfa`](https://github.com/Krande/adapy/commit/5a48cfac0045bb513c924836a9fc4926296f8979))


## v0.207.2 (2026-12-17)

### Bug Fixes

- Stop running git from adapy, and percent-encode scope and blob keys in CLI URLs
  ([#688](https://github.com/Krande/adapy/pull/688),
  [`c387617`](https://github.com/Krande/adapy/commit/c387617879aaa08558153676cafd7c53fe2ba106))


## v0.207.1 (2026-12-17)

### Bug Fixes

- **hexpipe**: Sweep retry state, even cap seeds, ladder caps, fewer partition cells
  ([#684](https://github.com/Krande/adapy/pull/684),
  [`641c0cf`](https://github.com/Krande/adapy/commit/641c0cfd3e342c1871d423455fc26d84176f1fc3))


## v0.207.0 (2026-12-16)

### Features

- **viewer**: Feedback panel with records, attachments and a log of one's own reports
  ([#686](https://github.com/Krande/adapy/pull/686),
  [`43ab765`](https://github.com/Krande/adapy/commit/43ab765757a24f3007d039ee1c1766bf0910e8d1))


## v0.206.1 (2026-12-16)

### Bug Fixes

- Adacpp 0.58.5 (STEP length units in the browser) and a release-watch for adacpp
  ([#685](https://github.com/Krande/adapy/pull/685),
  [`c1ec21f`](https://github.com/Krande/adapy/commit/c1ec21fb83cef7980bf606e2c5dee2e6643e67bd))


## v0.206.0 (2026-12-16)

### Features

- **partition**: Add cellular ACIS (.sat) export option to Download input
  ([#683](https://github.com/Krande/adapy/pull/683),
  [`4c753b0`](https://github.com/Krande/adapy/commit/4c753b0c16b88fd08a079e8fe4cb683d2254f1b9))


## v0.205.1 (2026-12-16)

### Bug Fixes

- **parity**: Judge the FEM mesh by its own extent and name objects a read-back failed to tessellate
  ([#682](https://github.com/Krande/adapy/pull/682),
  [`f57f514`](https://github.com/Krande/adapy/commit/f57f5143adb331ea96ce544b141420237a0cdaeb))


## v0.205.0 (2026-12-16)

### Features

- **fea**: Publish partition.step and self-contained .adafea bundle download
  ([#666](https://github.com/Krande/adapy/pull/666),
  [`02f6922`](https://github.com/Krande/adapy/commit/02f6922c7cd6e67459d7ad443ebca614ea31d863))


## v0.204.0 (2026-12-16)

### Features

- **hexpipe**: Plate extraction from solids ([#679](https://github.com/Krande/adapy/pull/679),
  [`c409418`](https://github.com/Krande/adapy/commit/c4094183151e3f2a27ef0eeb5a07504582f3a07c))


## v0.203.4 (2026-12-16)

### Bug Fixes

- Read a SIN once for its GLB, from its record index when stored; route clash details by spec;
  parity-check .gnx sources ([#681](https://github.com/Krande/adapy/pull/681),
  [`61167f0`](https://github.com/Krande/adapy/commit/61167f012824c396062ed84f2a3614135259ed48))


## v0.203.3 (2026-12-16)

### Bug Fixes

- Conversions that stopped on multi-part decks, skewed placements, B-spline sweeps, ACIS bodies,
  offset beams, primitive clashes and empty models; less SIN and FE GLB memory
  ([#676](https://github.com/Krande/adapy/pull/676),
  [`01974ae`](https://github.com/Krande/adapy/commit/01974ae529d108405313875241e37bc12169b6ae))


## v0.203.2 (2026-12-16)

### Bug Fixes

- Packaged test-run mark warnings; CLI HTTP client (ada files, build upload, viewer remote) on the
  standard library ([#675](https://github.com/Krande/adapy/pull/675),
  [`765ec25`](https://github.com/Krande/adapy/commit/765ec25ba888a95950461dc30e1c240a4aa0d49c))


## v0.203.1 (2026-12-15)

### Bug Fixes

- **audit**: Issue bot on Forgejo + bundles on internal hosts; STEP length units; code-scanning
  fixes ([#677](https://github.com/Krande/adapy/pull/677),
  [`7e92067`](https://github.com/Krande/adapy/commit/7e920673754358d67031a3fd5f7d79a3d02316c9))


## v0.203.0 (2026-12-15)

### Features

- **viewer**: Parallel browser asset builds for bulk loads; progress for browser model exports;
  audit issue debug bundles ([#673](https://github.com/Krande/adapy/pull/673),
  [`982fac9`](https://github.com/Krande/adapy/commit/982fac95a87b0e3f4296953ec17786c3f9afbb0a))


## v0.202.7 (2026-12-15)

### Bug Fixes

- **viewer**: A solid-looking section plane gizmo, and a Perspective view command
  ([#671](https://github.com/Krande/adapy/pull/671),
  [`86aca7f`](https://github.com/Krande/adapy/commit/86aca7f6df74cbe3a16a2deefd1d6a16ee9e9e1e))


## v0.202.6 (2026-12-15)

### Bug Fixes

- A deck converts to MED whatever its analysis steps are
  ([#670](https://github.com/Krande/adapy/pull/670),
  [`729fa7c`](https://github.com/Krande/adapy/commit/729fa7cfe62ec115dc12609a62223b678c81692c))


## v0.202.5 (2026-12-15)

### Bug Fixes

- Report or refuse silently dropped geometry and results, and keep tessellation settings out of
  os.environ ([#672](https://github.com/Krande/adapy/pull/672),
  [`b8e73ca`](https://github.com/Krande/adapy/commit/b8e73ca6b9142afbfc5a0a3a651a3e9dcbaa4930))


## v0.202.4 (2026-12-14)

### Bug Fixes

- **rest**: Apply the job gates in local mode, and retry the queue connect with a readiness endpoint
  ([#669](https://github.com/Krande/adapy/pull/669),
  [`8c8396b`](https://github.com/Krande/adapy/commit/8c8396baa5992296fc29f8bf2098d68a23b282ee))


## v0.202.3 (2026-12-14)

### Bug Fixes

- **rest**: Compare-and-set job updates, non-blocking local queue waits, and safe wsock client
  removal ([#668](https://github.com/Krande/adapy/pull/668),
  [`216e832`](https://github.com/Krande/adapy/commit/216e8325f4fccef266c5a0bbe03f5fb39dca8e8a))

### Chores

- Tidy comment wording and fix CI scope paths ([#667](https://github.com/Krande/adapy/pull/667),
  [`4884806`](https://github.com/Krande/adapy/commit/48848064575951c79b4e3610d31f038267d22258))


## v0.202.2 (2026-12-13)

### Bug Fixes

- **frontend**: Sync FEA multi-viewport cameras, edges, settings, steps/fields, and active controls
  ([#665](https://github.com/Krande/adapy/pull/665),
  [`e05dd83`](https://github.com/Krande/adapy/commit/e05dd8349ea625fd6974f59b027ed49e5dcde2cc))


## v0.202.1 (2026-12-13)

### Bug Fixes

- **frontend**: Preserve shell mode toolbars in ModeToolbarRegion and preload engines before opening
  new models ([#664](https://github.com/Krande/adapy/pull/664),
  [`6c5facd`](https://github.com/Krande/adapy/commit/6c5facd85dc09f0995eab6d2f168046aba2c78ca))


## v0.202.0 (2026-12-13)

### Features

- **frontend**: UI responsiveness, BVH mesh picking, O(|hidden|), numeric skin hashing & bundle
  splitting ([#663](https://github.com/Krande/adapy/pull/663),
  [`a519dc2`](https://github.com/Krande/adapy/commit/a519dc28b8f52f33e6284255eb6a79c0e830eab3))


## v0.201.0 (2026-12-12)

### Features

- **partition,viewport,hexpipe**: Element pick mode, quality edges, WebGPU perf, and cusp quality
  fixes ([#662](https://github.com/Krande/adapy/pull/662),
  [`7b5de01`](https://github.com/Krande/adapy/commit/7b5de019067e49662364eb90f22c52fb32245425))


## v0.200.0 (2026-12-12)

### Features

- **hexpipe,frontend,occ**: Partition opacity slider, sliver fixes, coplanar snap & OCC
  replace_face_planes ([#661](https://github.com/Krande/adapy/pull/661),
  [`ed47813`](https://github.com/Krande/adapy/commit/ed478133f20fabdcb2d9bccf2b91fa2980b7e2f1))


## v0.199.0 (2026-12-11)

### Features

- Hexpipe partition/mesh pipeline, viewer partition UI upgrades, exact adacpp sweeps, and ada-cpp
  0.58 alignment ([#656](https://github.com/Krande/adapy/pull/656),
  [`d3003fc`](https://github.com/Krande/adapy/commit/d3003fcc691439736d069978c1f2e6acd348fc98))


## v0.198.1 (2026-12-10)

### Bug Fixes

- **worker**: Keep template docs out of the registration heartbeat
  ([#659](https://github.com/Krande/adapy/pull/659),
  [`46a5c50`](https://github.com/Krande/adapy/commit/46a5c50d45ffdcb33e2bad80f24a71362fd021dd))

### Chores

- **clash**: Stop ada.clash and ada.comms.rest importing each other
  ([#658](https://github.com/Krande/adapy/pull/658),
  [`70ba84e`](https://github.com/Krande/adapy/commit/70ba84e9fb6ef2e4e007f0f5bdf5fbb9303d2384))


## v0.198.0 (2026-12-08)

### Features

- **viewer**: Compiled-result seam, mass/COG overlay, loft editing, transparent view, cascade delete
  and builder fixes ([#639](https://github.com/Krande/adapy/pull/639),
  [`be3731f`](https://github.com/Krande/adapy/commit/be3731f0cb9ec47d8f84a09f1d87bc1b8375eebb))


## v0.197.0 (2026-12-07)

### Features

- FEA partition mode in ADA Studio (v1) ([#655](https://github.com/Krande/adapy/pull/655),
  [`50d89aa`](https://github.com/Krande/adapy/commit/50d89aaea84b4dadcf795baf04da78dd4f081e2a))


## v0.196.0 (2026-12-05)

### Features

- E3D member cuts that cut the GENSEC (beam_boolean)
  ([#654](https://github.com/Krande/adapy/pull/654),
  [`47d8eb7`](https://github.com/Krande/adapy/commit/47d8eb7ab167037526cfbc6c83808d9562a6f2de))


## v0.195.0 (2026-12-05)

### Features

- E3D writer conventions (plate cuts, stepped tapers); beams land where adapy draws them; catalogue
  alternatives in a useful order ([#653](https://github.com/Krande/adapy/pull/653),
  [`e40207b`](https://github.com/Krande/adapy/commit/e40207b2913fac3170c3c76586d2d1911f4c1b6f))


## v0.194.0 (2026-12-04)

### Features

- **viewer**: Scene cameras with an animation timeline, and a P&ID (DEXPI) bound to a procedural
  model ([#647](https://github.com/Krande/adapy/pull/647),
  [`b50c421`](https://github.com/Krande/adapy/commit/b50c421d7019e54dec3132176d83f4dd1fffcec6))


## v0.193.2 (2026-12-03)

### Bug Fixes

- Native IFC writer is the default (ada-cpp 0.53, level-3 records); section outlines cached on
  values ([#648](https://github.com/Krande/adapy/pull/648),
  [`a58e9f4`](https://github.com/Krande/adapy/commit/a58e9f40dab292786975bbcf36d8eaed17eac3b0))


## v0.193.1 (2026-12-03)

### Bug Fixes

- STEP tessellation pool stops respawning workers that die on start; fem_tasks imports gmsh lazily
  ([#651](https://github.com/Krande/adapy/pull/651),
  [`c5071c2`](https://github.com/Krande/adapy/commit/c5071c29be980cbb9363d2bacbc11f559d6847a9))


## v0.193.0 (2026-12-03)

### Features

- Remember the plugin-access gates workers advertise
  ([#650](https://github.com/Krande/adapy/pull/650),
  [`a374a85`](https://github.com/Krande/adapy/commit/a374a855b6ab7e5f8409e267035a55499b1a0595))


## v0.192.8 (2026-12-03)

### Bug Fixes

- A browser build's procedural toast stays done after its upload is stored
  ([#649](https://github.com/Krande/adapy/pull/649),
  [`4c9cb8d`](https://github.com/Krande/adapy/commit/4c9cb8d56d74edcd9e5f9b1ffa9b3c45ef331d8a))


## v0.192.7 (2026-12-03)

### Bug Fixes

- No exception text in the asset providers listing
  ([#645](https://github.com/Krande/adapy/pull/645),
  [`dfbec11`](https://github.com/Krande/adapy/commit/dfbec1105a9d0fcb0fd5e03d973ae1657e7ba5d5))


## v0.192.6 (2026-12-03)

### Bug Fixes

- Native IFC writer at parity (placement, GlobalIds, writer records level 2), one export plan for
  both IFC writers, ada-cpp 0.52 ([#643](https://github.com/Krande/adapy/pull/643),
  [`bf60540`](https://github.com/Krande/adapy/commit/bf605400e0adb26e00fe7dbe37328ca368cf278d))


## v0.192.5 (2026-12-03)

### Bug Fixes

- Provider options panel never saves an empty listing, shows survey context, follows long choices
  jobs ([#646](https://github.com/Krande/adapy/pull/646),
  [`266ff05`](https://github.com/Krande/adapy/commit/266ff05899019350b9e8e6296dc56dbc8f6dd18a))


## v0.192.4 (2026-12-03)

### Bug Fixes

- Resolve open code scanning and Dependabot alerts
  ([#644](https://github.com/Krande/adapy/pull/644),
  [`fe20b7f`](https://github.com/Krande/adapy/commit/fe20b7f9829400076190bf8b3bf4ae6c4330a72a))


## v0.192.3 (2026-12-03)

### Bug Fixes

- Install heavy Pyodide runtime stacks (ifcopenshell) only when a job imports them
  ([#642](https://github.com/Krande/adapy/pull/642),
  [`d0b76bb`](https://github.com/Krande/adapy/commit/d0b76bbd5e5d1851093eebf5c2ed810a8f5522af))


## v0.192.2 (2026-12-03)

### Bug Fixes

- Connection scopes dropdown keeps its choice; gated simulation runs viewable with no worker online,
  only where the gate is on ([#640](https://github.com/Krande/adapy/pull/640),
  [`f7dd333`](https://github.com/Krande/adapy/commit/f7dd333e58efc96e491f9b30492db83203ee7c3d))


## v0.192.1 (2026-12-03)

### Bug Fixes

- Store browser-built procedural compiles; one stored compile per model
  ([#638](https://github.com/Krande/adapy/pull/638),
  [`0a4e53a`](https://github.com/Krande/adapy/commit/0a4e53a21d82ea97d32293885a71d6b74b31d1a1))

### Chores

- **ci**: Run deputy on pull_request and push instead of pull_request_target
  ([#641](https://github.com/Krande/adapy/pull/641),
  [`a140ac7`](https://github.com/Krande/adapy/commit/a140ac7d198a723c13a33054847ad33c4075aaf8))


## v0.192.0 (2026-12-02)

### Features

- File drop anywhere with a store dialog, per-UI Simulation tab layout (asTab.group), SIN Model tab;
  fix viewer keys on the three.js-free viewport, GLB welds/mass points, Genie set refs
  ([#637](https://github.com/Krande/adapy/pull/637),
  [`ad88b32`](https://github.com/Krande/adapy/commit/ad88b32cf213be1cfa4deb1c1a8fd3c3291ba5d8))


## v0.191.0 (2026-12-02)

### Features

- **e3d**: Strict macro writing, catalogue needs and a placement plan
  ([#634](https://github.com/Krande/adapy/pull/634),
  [`523aced`](https://github.com/Krande/adapy/commit/523aced5d1669ee2eced7d7aaf722cfc0923d3e8))


## v0.190.1 (2026-12-02)

### Bug Fixes

- **cad**: One source loader for worker and browser; Pyodide STEP reads use adacpp's C++ parser;
  strict STEP reads never drop solids ([#633](https://github.com/Krande/adapy/pull/633),
  [`f7b3abe`](https://github.com/Krande/adapy/commit/f7b3abe12e364e74fe34e8abf81452f9e1e8d442))


## v0.190.0 (2026-12-02)

### Features

- Bulk keep-provider for duplicates across providers
  ([#631](https://github.com/Krande/adapy/pull/631),
  [`0d4bfeb`](https://github.com/Krande/adapy/commit/0d4bfeb2cca38f6be590991a2daa61a7f1214acc))


## v0.189.1 (2026-12-02)

### Bug Fixes

- **sat**: Read GeniE binary (SAB) bodies with curved faces
  ([#632](https://github.com/Krande/adapy/pull/632),
  [`8312150`](https://github.com/Krande/adapy/commit/831215078b29b8672692cff604018dcae12f464c))


## v0.189.0 (2026-12-02)

### Features

- **viewer**: Mirror, settings profiles, panel reveal, colour by design properties, and builder
  fixes ([#617](https://github.com/Krande/adapy/pull/617),
  [`56c1aec`](https://github.com/Krande/adapy/commit/56c1aec614409c64e8bc2955ce10c9628791e5ab))


## v0.188.0 (2026-12-01)

### Features

- Attribute value suggestions load a page at a time, with server-side prefix search
  ([#630](https://github.com/Krande/adapy/pull/630),
  [`c4a3b48`](https://github.com/Krande/adapy/commit/c4a3b4826b5a025a920d56557b82dbb22a29556a))


## v0.187.1 (2026-12-01)

### Bug Fixes

- The Pyodide job watchdog tells a slow install from a stuck one
  ([#629](https://github.com/Krande/adapy/pull/629),
  [`fc1d926`](https://github.com/Krande/adapy/commit/fc1d92646f749e13246675ff39ba7928b3b1e474))


## v0.187.0 (2026-12-01)

### Features

- Database purge and cross-provider precedence, Kill for browser jobs, face highlight and hidden
  derived namespaces ([#628](https://github.com/Krande/adapy/pull/628),
  [`02059e9`](https://github.com/Krande/adapy/commit/02059e92a32ffeedaaec6657ad56f42214786974))


## v0.186.0 (2026-12-01)

### Features

- Ada-cpp 0.50.1, native SIN record indexes, large result files that open in the browser without
  downloading them whole, composed-shell chrome keys fixed, and one scene frame for both viewports
  ([#626](https://github.com/Krande/adapy/pull/626),
  [`99135a9`](https://github.com/Krande/adapy/commit/99135a938e52f6f1fc3d5563d70b0c89cc40c58e))


## v0.185.0 (2026-11-30)

### Features

- Faster Pyodide cold start: trimesh off the import ada path, install progress counted by the job
  watchdog ([#625](https://github.com/Krande/adapy/pull/625),
  [`f5a2968`](https://github.com/Krande/adapy/commit/f5a2968c6bae60541cb8f5d449c6f2d526d8ee35))


## v0.184.2 (2026-11-30)

### Bug Fixes

- **viewer**: Refetch worker-advertised catalogs when the advertisements move
  ([#624](https://github.com/Krande/adapy/pull/624),
  [`6433443`](https://github.com/Krande/adapy/commit/6433443955f277089a9a11fe2f1102a1b3eba544))


## v0.184.1 (2026-11-30)

### Bug Fixes

- **meshing**: Partition plates in one OCC fragment; gmsh no longer meshes superseded surfaces
  ([#623](https://github.com/Krande/adapy/pull/623),
  [`9d54703`](https://github.com/Krande/adapy/commit/9d54703c14904d60c95be34f21c1f42b88f769c1))


## v0.184.0 (2026-11-30)

### Features

- **fea**: The browser's SIN base bake opens from a record index it is given, and ships it
  ([#621](https://github.com/Krande/adapy/pull/621),
  [`f1e9c1d`](https://github.com/Krande/adapy/commit/f1e9c1d1893d1bc2378b3ebbae215fb547de9c44))


## v0.183.0 (2026-11-30)

### Features

- **fea**: Download a SIN into its OPFS copy before the browser base bake opens it
  ([#620](https://github.com/Krande/adapy/pull/620),
  [`d8781f1`](https://github.com/Krande/adapy/commit/d8781f1d8d8c5c7e7720cd1ba7162682e38fe82d))


## v0.182.1 (2026-11-30)

### Bug Fixes

- **fea**: Solid beams from a later manifest, unloaded results stay unloaded, SIN bake progress
  follows its reading ([#619](https://github.com/Krande/adapy/pull/619),
  [`9050a15`](https://github.com/Krande/adapy/commit/9050a157f2f5fec0eae88a664e428b8eb73d75ee))


## v0.182.0 (2026-11-29)

### Features

- **fea**: Lazy browser SIN bake — mesh and first step first, other steps on request
  ([#616](https://github.com/Krande/adapy/pull/616),
  [`8897a86`](https://github.com/Krande/adapy/commit/8897a86256724b1d772022935e9b2addf28d5932))


## v0.181.0 (2026-11-28)

### Features

- **export**: One glTF/GLB export path, native NGEOM writer first
  ([#615](https://github.com/Krande/adapy/pull/615),
  [`55aa739`](https://github.com/Krande/adapy/commit/55aa739b09f52f46d0b0e6523c4a404ed348cc06))


## v0.180.0 (2026-11-28)

### Features

- **ifc**: Native IFC backend: members, no ifcopenshell at runtime, parity corpus
  ([#614](https://github.com/Krande/adapy/pull/614),
  [`737f651`](https://github.com/Krande/adapy/commit/737f65176d90f6413aa82b6d62c74922b28b9af3))


## v0.179.0 (2026-11-28)

### Features

- Browser-first compute, admin execution policy, opt-in worker access
  ([#609](https://github.com/Krande/adapy/pull/609),
  [`3b0588d`](https://github.com/Krande/adapy/commit/3b0588d1a287da738825f7d4a87be0dbdc4f4a90))


## v0.178.2 (2026-11-27)

### Bug Fixes

- **ifc**: Native IFC reader keeps product names; native member scan keeps beam orientation
  ([#613](https://github.com/Krande/adapy/pull/613),
  [`aabb19e`](https://github.com/Krande/adapy/commit/aabb19eafe47a8990983267620a32b0f260934bc))


## v0.178.1 (2026-11-27)

### Bug Fixes

- **ifc**: Read a half-space-cut beam and a rounded hollow POLY section back as they were written
  ([#612](https://github.com/Krande/adapy/pull/612),
  [`d5458e2`](https://github.com/Krande/adapy/commit/d5458e2847c73311844ea7a61143f4fd5dffeb50))


## v0.178.0 (2026-11-27)

### Features

- **sweeps**: Full export of only the collections missing one
  ([#611](https://github.com/Krande/adapy/pull/611),
  [`64f33c6`](https://github.com/Krande/adapy/commit/64f33c6f7527beb37a2fc624870f2bb84b2c87fa))


## v0.177.1 (2026-11-27)

### Bug Fixes

- **clash**: Clash and selection-export routes read group members through provider grants
  ([#610](https://github.com/Krande/adapy/pull/610),
  [`5506ed7`](https://github.com/Krande/adapy/commit/5506ed758da627bf65a338134a5e86eb73a8b3ac))


## v0.177.0 (2026-11-27)

### Features

- In-browser compute by default, opt-in worker pool access per user
  ([#608](https://github.com/Krande/adapy/pull/608),
  [`f4c424b`](https://github.com/Krande/adapy/commit/f4c424b55afaed1b83830e2eb81d59f76bae13d0))


## v0.176.1 (2026-11-27)

### Bug Fixes

- **viewer**: Skip the auto-compile of an empty doc for every engine
  ([#607](https://github.com/Krande/adapy/pull/607),
  [`7c15cd2`](https://github.com/Krande/adapy/commit/7c15cd2e64ddd34e26d480fc8db1e1cf6e90e347))


## v0.176.0 (2026-11-26)

### Features

- **viewer**: Per-structure origin in the cell builder
  ([#600](https://github.com/Krande/adapy/pull/600),
  [`b44b16f`](https://github.com/Krande/adapy/commit/b44b16f0267ca50bc36ffbbecab1da2c1733f7d1))


## v0.175.0 (2026-11-26)

### Features

- **clash**: Complete the convex-contact check for in-process callers
  ([#606](https://github.com/Krande/adapy/pull/606),
  [`e1a7fc1`](https://github.com/Krande/adapy/commit/e1a7fc12fb8ac4124d693c58a20af6db79412581))


## v0.174.1 (2026-11-25)

### Bug Fixes

- Ada dev connections on plain ada-py, clash clicks open no panel, sharper contact criteria
  ([#605](https://github.com/Krande/adapy/pull/605),
  [`e438f68`](https://github.com/Krande/adapy/commit/e438f68de56ecfd2a825798be9b9592ee720ef49))


## v0.174.0 (2026-11-25)

### Features

- Scope-gated plugins, turned on per scope or per user (plugin API 1.41.0)
  ([#604](https://github.com/Krande/adapy/pull/604),
  [`e035676`](https://github.com/Krande/adapy/commit/e0356769cd9ea973cd5f79875caa077c4851e449))


## v0.173.0 (2026-11-24)

### Features

- **workers**: Job grants: remote workers get per-job storage access over NATS instead of storage
  keys ([#603](https://github.com/Krande/adapy/pull/603),
  [`06b5c0d`](https://github.com/Krande/adapy/commit/06b5c0d78ef31362a443e1336a932a22777906a8))


## v0.172.1 (2026-11-23)

### Bug Fixes

- Six small fixes (fem .odb suffix, config env parsing, CLI exit codes, OpenCourant exe lookup,
  kernel fixture contract) ([#602](https://github.com/Krande/adapy/pull/602),
  [`eacbbe3`](https://github.com/Krande/adapy/commit/eacbbe329d3e32a7bd505fbd3ae14c00c025dbdb))


## v0.172.0 (2026-11-23)

### Features

- **viewer**: Visual effects at runtime for plugins (ctx.effects, plugin API 1.40.0)
  ([#601](https://github.com/Krande/adapy/pull/601),
  [`ec58f24`](https://github.com/Krande/adapy/commit/ec58f242cb0ee86214c3dee1dfd2bec1dc2ba0a5))


## v0.171.0 (2026-11-23)

### Features

- Precise timeline scrubbing; move runs between batches and delete runs or batches; robot bundles
  carry source files ([#598](https://github.com/Krande/adapy/pull/598),
  [`a92d3e8`](https://github.com/Krande/adapy/commit/a92d3e8ef7a3e8b93e64a53ba18135931d8ec446))


## v0.170.0 (2026-11-23)

### Features

- **viewer**: Visual effects as plain data (EffectSpec), drawn by the native viewport, with tone
  mapping, bloom, environment lighting and appearance presets (plugin API 1.38.0)
  ([#597](https://github.com/Krande/adapy/pull/597),
  [`21f5460`](https://github.com/Krande/adapy/commit/21f54609abda2e6f6af173854246468e6de5bd9d))


## v0.169.3 (2026-11-23)

### Bug Fixes

- **storage**: Downloads start at once from a presigned URL instead of through the API
  ([#596](https://github.com/Krande/adapy/pull/596),
  [`eb0399a`](https://github.com/Krande/adapy/commit/eb0399a241376dd06ce173a655679edc52354b02))


## v0.169.2 (2026-11-23)

### Bug Fixes

- **simulations**: Non-finite floats in run records no longer 500 the run routes
  ([#595](https://github.com/Krande/adapy/pull/595),
  [`9c095a9`](https://github.com/Krande/adapy/commit/9c095a997962afbbe04ba0c24568bd2392258f25))


## v0.169.1 (2026-11-22)

### Bug Fixes

- **robot-bundles**: Stream bundle uploads and imports without local copies
  ([#594](https://github.com/Krande/adapy/pull/594),
  [`d39fec7`](https://github.com/Krande/adapy/commit/d39fec7e2783b8f380ef51b9b3f5547146491a95))

### Chores

- **docs**: Say what /api/settings/public.* answers without a database
  ([#593](https://github.com/Krande/adapy/pull/593),
  [`aeb32a6`](https://github.com/Krande/adapy/commit/aeb32a6dc1c75cff395dd9887034beef21bb5f95))


## v0.169.0 (2026-11-22)

### Features

- Export and import robot assets as .adabots bundles (plugin API 1.37.0)
  ([#592](https://github.com/Krande/adapy/pull/592),
  [`68607b6`](https://github.com/Krande/adapy/commit/68607b686c859254530cc2b6f9ea386e4a9071f5))


## v0.168.0 (2026-11-21)

### Features

- Per-element associations of contacts, connections, welds and simulation runs
  ([#591](https://github.com/Krande/adapy/pull/591),
  [`225ded1`](https://github.com/Krande/adapy/commit/225ded12868ab56b2868c211012e082f66e94cba))


## v0.167.0 (2026-11-21)

### Features

- Construction modes, simulation batches and concurrent worker jobs (plugin API 1.35.0)
  ([#590](https://github.com/Krande/adapy/pull/590),
  [`0a698fb`](https://github.com/Krande/adapy/commit/0a698fb856a750c7e94756d285e902d33762a489))


## v0.166.1 (2026-11-21)

### Bug Fixes

- **clash**: The contact patch picks the incoming member, and a detail run welds each seam once
  ([#588](https://github.com/Krande/adapy/pull/588),
  [`ef7715f`](https://github.com/Krande/adapy/commit/ef7715f3ba4c72971d23afc3e9715bc93fd4711e))


## v0.166.0 (2026-11-21)

### Features

- **viewer**: One overlay manager for what is drawn over the scene
  ([#587](https://github.com/Krande/adapy/pull/587),
  [`6944e24`](https://github.com/Krande/adapy/commit/6944e2420c355da1ed01900e8a348eae14bef754))


## v0.165.0 (2026-11-21)

### Features

- **scene**: Saved scene states; a detail model's Load restores its clash check
  ([#586](https://github.com/Krande/adapy/pull/586),
  [`feda6a2`](https://github.com/Krande/adapy/commit/feda6a240d6e9d7a5f256a0dd0b786c532a6867f))


## v0.164.4 (2026-11-20)

### Bug Fixes

- **viewer**: FEA results shaded in the legend's hue with edge settings; WebGPU viewport lists
  results by file name and drops stale face highlights
  ([#585](https://github.com/Krande/adapy/pull/585),
  [`133196e`](https://github.com/Krande/adapy/commit/133196e0c133638677fef4025121fd5a8824e356))


## v0.164.3 (2026-11-20)

### Bug Fixes

- **ci**: The committed viewer bundle carries a stamp of its inputs, checked on every PR and rebuilt
  by a bot ([#582](https://github.com/Krande/adapy/pull/582),
  [`7e53147`](https://github.com/Krande/adapy/commit/7e531479392d6bdf74e43a88657a8ee2c34108a9))


## v0.164.2 (2026-11-20)

### Bug Fixes

- **viewer**: Native builder parity with three.js, the renderer built from adacpp 0.44.0, nodal
  colour ranges with beam solids ([#580](https://github.com/Krande/adapy/pull/580),
  [`ff51ea5`](https://github.com/Krande/adapy/commit/ff51ea5b4562784911c23b403a8e327f5f59a8db))


## v0.164.1 (2026-11-20)

### Bug Fixes

- Weld labels on their line; clash jobs read provider-store members through grants; run outcome
  colour; ctx.scene.loadSavedGroup and Scene panel plugin tabs (plugin API 1.33.0)
  ([#573](https://github.com/Krande/adapy/pull/573),
  [`058ba62`](https://github.com/Krande/adapy/commit/058ba625f7e94ff1e1f1e0a186e06d5971706bb6))


## v0.164.0 (2026-11-20)

### Features

- **viewer**: The cell builder on the three.js-free viewport
  ([#579](https://github.com/Krande/adapy/pull/579),
  [`3f4cb95`](https://github.com/Krande/adapy/commit/3f4cb959a904a8db5e931897e4c8c8b0eebb7964))


## v0.163.0 (2026-11-20)

### Features

- **viewer**: Core's modes as typed constants, their behaviour assigned per UI (plugin API 1.32.0)
  ([#578](https://github.com/Krande/adapy/pull/578),
  [`e41ad1d`](https://github.com/Krande/adapy/commit/e41ad1dd1d32686403dac810642ca77e9b7d74ca))


## v0.162.1 (2026-11-19)

### Bug Fixes

- Admin providers, in-browser FEM conversion and provider IFC sweeps
  ([#576](https://github.com/Krande/adapy/pull/576),
  [`dc0ba25`](https://github.com/Krande/adapy/commit/dc0ba2501bd45974ae6b7fb8209e2b43876dbf7b))


## v0.162.0 (2026-11-19)

### Features

- **viewer**: Add and rename in the cell builder; what an engine's modifications editor needs (doc
  extras, selection boxes) ([#567](https://github.com/Krande/adapy/pull/567),
  [`fbe06f6`](https://github.com/Krande/adapy/commit/fbe06f67ce632a66897966eea2cc58fffc3fd6c0))


## v0.161.5 (2026-11-19)

### Bug Fixes

- The job memory watchdog no longer counts reclaimable file-backed pages
  ([#575](https://github.com/Krande/adapy/pull/575),
  [`230d110`](https://github.com/Krande/adapy/commit/230d110e69ac478ba3d9283faa082c344f32da82))


## v0.161.4 (2026-11-19)

### Bug Fixes

- Wait for the canvas before opening an FEA result pushed to the viewer
  ([#574](https://github.com/Krande/adapy/pull/574),
  [`14ea94d`](https://github.com/Krande/adapy/commit/14ea94de949bd20d64dcc2ab082594f6f893394a))


## v0.161.3 (2026-11-19)

### Bug Fixes

- **viewer**: One path clears the scene, plugin overlays included (plugin API 1.30.0); Inspect-built
  joints annotated on either viewport; bead-solid welds to IFC; drawing seams hide what is behind;
  r_inner in section dicts; OCC volume accuracy and absolute tessellation deflection
  ([#572](https://github.com/Krande/adapy/pull/572),
  [`fa7cc78`](https://github.com/Krande/adapy/commit/fa7cc787c642973a9d0cf54c9d1d3d38eb228795))


## v0.161.2 (2026-11-18)

### Bug Fixes

- **viewer**: Models loaded one after another keep their trees; a plugin highlights objects
  (1.29.0); joint tabs in the Connections panel ([#565](https://github.com/Krande/adapy/pull/565),
  [`98a38ca`](https://github.com/Krande/adapy/commit/98a38cab09f071f1bd9a7ff8da87636c37aaa936))


## v0.161.1 (2026-11-18)

### Bug Fixes

- **ci**: Every PR runs the full suite on a built viewer, fork or not; the branch tests run on main
  ([#566](https://github.com/Krande/adapy/pull/566),
  [`933c973`](https://github.com/Krande/adapy/commit/933c9730fca315ec7814dab73f4ee207ed363209))


## v0.161.0 (2026-11-18)

### Chores

- **deps**: Bump Krande/deputy from 0.9.0 to 0.10.0 in the dependencies group
  ([#558](https://github.com/Krande/adapy/pull/558),
  [`282b3ce`](https://github.com/Krande/adapy/commit/282b3ce56f1b22d13f99a753994c19b735970d12))

### Features

- **viewer**: A compile keeps the camera, the resized cell's dimensions, an orthographic view
  ([#545](https://github.com/Krande/adapy/pull/545),
  [`0bd1214`](https://github.com/Krande/adapy/commit/0bd12145bfe481e45928feb16f35a7769ebb2dc2))


## v0.160.1 (2026-11-18)

### Bug Fixes

- **sesam**: Leave out an RDRESCMB record that is no combination of the file's result cases
  ([#557](https://github.com/Krande/adapy/pull/557),
  [`a902305`](https://github.com/Krande/adapy/commit/a902305be70c7a6dadca835a39a41394f7b10669))


## v0.160.0 (2026-11-18)

### Chores

- **refactor**: Split the largest backend and viewer files into modules
  ([#563](https://github.com/Krande/adapy/pull/563),
  [`b79ac0c`](https://github.com/Krande/adapy/commit/b79ac0c4edacb8f5aaaac993338e3e479f4ac014))

### Features

- **viewer**: A plugin asks where two objects of the loaded models touch (plugin API 1.27.0)
  ([#564](https://github.com/Krande/adapy/pull/564),
  [`7a2cc7a`](https://github.com/Krande/adapy/commit/7a2cc7a0614342ad53da42ec8de814cd20521d57))


## v0.159.0 (2026-11-17)

### Features

- **viewer**: A plugin can take the scene's clicks (plugin API 1.26.0); a granted search hit can be
  shown and loaded ([#561](https://github.com/Krande/adapy/pull/561),
  [`e1173a2`](https://github.com/Krande/adapy/commit/e1173a22a75ae88e84e67d6db85a05fba0cfa853))


## v0.158.0 (2026-11-16)

### Features

- **viewer**: Choose which classic top bar buttons show; the row scrolls on a phone
  ([#560](https://github.com/Krande/adapy/pull/560),
  [`824fc03`](https://github.com/Krande/adapy/commit/824fc03316f870d1403a61596abc6a6c1c69b093))


## v0.157.1 (2026-11-16)

### Bug Fixes

- **viewer**: Themed simulation and connection panels; the connection builder builds only when asked
  ([#559](https://github.com/Krande/adapy/pull/559),
  [`a76910a`](https://github.com/Krande/adapy/commit/a76910a4163fb6600e1965c4d40330d50e57fa17))


## v0.157.0 (2026-11-16)

### Features

- Built-in specs and member lengths in the connection builder; straight weld seams in subjects
  ([#556](https://github.com/Krande/adapy/pull/556),
  [`6cf2fe7`](https://github.com/Krande/adapy/commit/6cf2fe70b3f83082801227e03c5583431871c65e))


## v0.156.0 (2026-11-15)

### Features

- **connections**: The connection builder works from the workers' specs; curved and closed weld
  seams ([#551](https://github.com/Krande/adapy/pull/551),
  [`349967e`](https://github.com/Krande/adapy/commit/349967e1ed395ed3db6e9240f4b05514e6bbfefa))


## v0.155.0 (2026-11-15)

### Chores

- Wait for a reloaded page before resending the model; browser tests once, Linux only
  ([#553](https://github.com/Krande/adapy/pull/553),
  [`e48eb6a`](https://github.com/Krande/adapy/commit/e48eb6a3e2db7e5dd04132623590edfc6f4a536f))

### Features

- **rest**: A queue-less server runs conversions and bakes in its own environment
  ([#549](https://github.com/Krande/adapy/pull/549),
  [`267e08c`](https://github.com/Krande/adapy/commit/267e08cb88f055c02ed53349f8996ebffa4b48e1))


## v0.154.0 (2026-11-14)

### Features

- **rest**: Procedural models on a local viewer without database or queue
  ([#539](https://github.com/Krande/adapy/pull/539),
  [`2a0f87c`](https://github.com/Krande/adapy/commit/2a0f87c37c12eb42eb7750cc8ca07c0e74e3ec90))


## v0.153.0 (2026-11-13)

### Features

- Run console, simulation subjects and remote hand-off; plugins pose loaded models (plugin API
  1.21.0) ([#547](https://github.com/Krande/adapy/pull/547),
  [`5f29cfb`](https://github.com/Krande/adapy/commit/5f29cfb9b829175aa4cfdb7416f7078f4bfeb446))


## v0.152.0 (2026-11-13)

### Features

- Compact, scrolling runs list in the simulations panel; the docs image no longer asks for Abaqus
  and Sesam ([#543](https://github.com/Krande/adapy/pull/543),
  [`5c9a0f5`](https://github.com/Krande/adapy/commit/5c9a0f544de0f0862b3e33c1aa57d5a5316dded6))


## v0.151.2 (2026-11-13)

### Bug Fixes

- **sat**: Pack SAB bodies in linear time ([#540](https://github.com/Krande/adapy/pull/540),
  [`2b9ffab`](https://github.com/Krande/adapy/commit/2b9ffab8d76da973494e149a1d1953e31352c50b))


## v0.151.1 (2026-11-13)

### Bug Fixes

- Layers added before the first model loads are drawn after it
  ([#542](https://github.com/Krande/adapy/pull/542),
  [`f839f7a`](https://github.com/Krande/adapy/commit/f839f7a602d7714c8615e6a112aaab28ec7db427))


## v0.151.0 (2026-11-12)

### Features

- **viewer**: A simulation's open-result button can say the run is live while it is going
  ([#541](https://github.com/Krande/adapy/pull/541),
  [`06bdc3d`](https://github.com/Krande/adapy/commit/06bdc3d7606b7a345b7f024929a1c92779a07476))


## v0.150.1 (2026-11-12)

### Bug Fixes

- **viewer**: Renderer switching keeps the model, WebGPU camera parity and 60 fps under a 3D mouse;
  a tabbed Settings window ([#538](https://github.com/Krande/adapy/pull/538),
  [`482ac20`](https://github.com/Krande/adapy/commit/482ac20870ea73743cf25396dcde2df132b4bacc))


## v0.150.0 (2026-11-11)

### Chores

- **deps**: Ada-cpp 0.42 in the environments and the viewer's wasm base image
  ([#536](https://github.com/Krande/adapy/pull/536),
  [`bdae94e`](https://github.com/Krande/adapy/commit/bdae94ea15d9a4c2d2fe5448992c8e1a3f870857))

### Features

- **viewer**: One look on every renderer: FEA colours that match the legend, appearance settings and
  a colour per object ([#537](https://github.com/Krande/adapy/pull/537),
  [`fb70007`](https://github.com/Krande/adapy/commit/fb700070cdb2049f5cd7f2d0ee75ca8f217c6c72))


## v0.149.1 (2026-11-11)

### Bug Fixes

- **fem**: A point mass on a plate or in a beam's span gets a node its elements hold
  ([#534](https://github.com/Krande/adapy/pull/534),
  [`988817a`](https://github.com/Krande/adapy/commit/988817a78d1a1e5bf65d41ee9b3049e212643f21))


## v0.149.0 (2026-11-11)

### Features

- **viewer**: Three.js-free viewport matches three.js: shared scene frame, grid and camera; status
  in Options; stats panel; edges hide with their objects
  ([#535](https://github.com/Krande/adapy/pull/535),
  [`624ad0b`](https://github.com/Krande/adapy/commit/624ad0b4444fad02f6203d27bda819c89dd146cc))


## v0.148.0 (2026-11-11)

### Features

- **connections**: Ada dev connections -- develop a connection library live in the studio
  ([#525](https://github.com/Krande/adapy/pull/525),
  [`61fdec4`](https://github.com/Krande/adapy/commit/61fdec4eaf551074bfce221996a4be0d62ee124e))


## v0.147.0 (2026-11-11)

### Features

- Layers that change over time, one playback clock and model animation on both viewports
  ([#533](https://github.com/Krande/adapy/pull/533),
  [`bb3e297`](https://github.com/Krande/adapy/commit/bb3e297b7e4d1605a241a6cddc0b9f950c195ef9))


## v0.146.1 (2026-11-11)

### Bug Fixes

- Clickable line-drawn beams and edge fade on the three.js-free viewport, and links for any loaded
  model ([#532](https://github.com/Krande/adapy/pull/532),
  [`5a96c12`](https://github.com/Krande/adapy/commit/5a96c126a7f2c4484238fb0e1fea979028f61c8e))


## v0.146.0 (2026-11-11)

### Features

- The last three.js-only viewer features on both viewports
  ([#531](https://github.com/Krande/adapy/pull/531),
  [`654b6b9`](https://github.com/Krande/adapy/commit/654b6b95cbe0f09324c821d52bd2132062fd3118))


## v0.145.0 (2026-11-11)

### Features

- The rest of the viewer on both viewports, and a simulation provider seam
  ([#530](https://github.com/Krande/adapy/pull/530),
  [`818d955`](https://github.com/Krande/adapy/commit/818d9553ad02e1f6608faa6266cd01dbd0ef10ff))


## v0.144.0 (2026-11-10)

### Features

- The viewer's panels, results and tools shared by both viewports, and faster model loads
  ([#529](https://github.com/Krande/adapy/pull/529),
  [`d97c9f3`](https://github.com/Krande/adapy/commit/d97c9f31e1782d64a797a0d1830b3d811187da5d))


## v0.143.0 (2026-11-10)

### Features

- Configurable camera controls, and commands, camera and sections shared by both viewports
  ([#528](https://github.com/Krande/adapy/pull/528),
  [`6109ebf`](https://github.com/Krande/adapy/commit/6109ebf29dbcdd91798da51823d9d0eeab2f8b43))


## v0.142.1 (2026-11-10)

### Bug Fixes

- Skip geometry that fails to tessellate, and make Kill on a load operation cancel it
  ([#527](https://github.com/Krande/adapy/pull/527),
  [`3c75cf9`](https://github.com/Krande/adapy/commit/3c75cf946c74f1cdca50e77d248563201493ee2d))


## v0.142.0 (2026-11-10)

### Features

- WebGPU renderer parity, a WebGPU-only mode and a three.js-free viewport
  ([#526](https://github.com/Krande/adapy/pull/526),
  [`7213ce9`](https://github.com/Krande/adapy/commit/7213ce91f2137b5e46b32e6ccec763bf394e501d))


## v0.141.0 (2026-11-10)

### Features

- **viewer**: Read the 3D mouse over the Gamepad API, no prompt
  ([#524](https://github.com/Krande/adapy/pull/524),
  [`c624be8`](https://github.com/Krande/adapy/commit/c624be87198fd8b6a95ce4c4691708dc4c31d86c))


## v0.140.0 (2026-11-10)

### Chores

- Tidy vocabulary gates, fixtures and docs wording
  ([#523](https://github.com/Krande/adapy/pull/523),
  [`027d9d6`](https://github.com/Krande/adapy/commit/027d9d62c694057f05eebf7e04fb97bce555e5b2))

### Features

- **fem**: Add NAFEMS LE1 and LE10 and cantilever closed forms to the verification report
  ([#518](https://github.com/Krande/adapy/pull/518),
  [`8937a3b`](https://github.com/Krande/adapy/commit/8937a3b0d1c06309558f1a22dbff865665329943))


## v0.139.7 (2026-11-10)

### Bug Fixes

- **docs,frontend**: Tighten docs server path containment and bump qs to 6.16.1
  ([#522](https://github.com/Krande/adapy/pull/522),
  [`45cd50d`](https://github.com/Krande/adapy/commit/45cd50d987d5b68b21e990c3db1208e644b66e5a))


## v0.139.6 (2026-11-09)

### Bug Fixes

- **cli**: Document the exit-code contract and correct three exit codes
  ([#521](https://github.com/Krande/adapy/pull/521),
  [`d1743fa`](https://github.com/Krande/adapy/commit/d1743fa0165595f5624284dbe2d9cfda70eaed58))


## v0.139.5 (2026-11-09)

### Bug Fixes

- **calculix**: Write three-node circular and flat-bar beams
  ([#520](https://github.com/Krande/adapy/pull/520),
  [`2c5c1b9`](https://github.com/Krande/adapy/commit/2c5c1b9bae0b3689e5ee5ad2e725a34b3800bc80))


## v0.139.4 (2026-11-09)

### Bug Fixes

- Resolve FE solver executables from Config first ([#519](https://github.com/Krande/adapy/pull/519),
  [`c4262bf`](https://github.com/Krande/adapy/commit/c4262bfe875f6f4a455a40f4e3768e495864532a))

### Chores

- Drop the tests-adacpp environment ([#517](https://github.com/Krande/adapy/pull/517),
  [`5954af1`](https://github.com/Krande/adapy/commit/5954af17a5421b940354b578195e93f6a0cda2db))


## v0.139.3 (2026-11-09)

### Bug Fixes

- **config**: Honour ADA_CONFIG_FILE and survive a deleted working directory
  ([#516](https://github.com/Krande/adapy/pull/516),
  [`3cda057`](https://github.com/Krande/adapy/commit/3cda05729657d271da33d655856f66d8fddf1c45))


## v0.139.2 (2026-11-09)

### Bug Fixes

- Build the frontend on Node 24 everywhere ([#515](https://github.com/Krande/adapy/pull/515),
  [`64882ca`](https://github.com/Krande/adapy/commit/64882cae0777e4d82a2e41697f8dacf0326f5e9f))


## v0.139.1 (2026-11-09)

### Bug Fixes

- **worker**: Retry asking the stream which pools hold jobs after a failed ask
  ([#514](https://github.com/Krande/adapy/pull/514),
  [`99c4ba3`](https://github.com/Krande/adapy/commit/99c4ba39fe35d53846bf327bc0d5fe18703105d4))


## v0.139.0 (2026-11-09)

### Features

- **viewer**: More generic UI in core, editable shortcuts, UI freeze, and remove the node editor
  ([#512](https://github.com/Krande/adapy/pull/512),
  [`8b75af1`](https://github.com/Krande/adapy/commit/8b75af1234988feb41175e8af2e431cdc46379fc))


## v0.138.7 (2026-11-09)

### Bug Fixes

- Refuse FEM formats with no writer and export missing API names
  ([#513](https://github.com/Krande/adapy/pull/513),
  [`65af708`](https://github.com/Krande/adapy/commit/65af708e2df3ddcbc8858d28475a30ff069c5524))


## v0.138.6 (2026-11-09)

### Bug Fixes

- Require Python 3.11 and reject a viewer bundle without the WebGPU renderer
  ([#511](https://github.com/Krande/adapy/pull/511),
  [`c6d3b13`](https://github.com/Krande/adapy/commit/c6d3b134f323517a34dd2534b92b16c0c1b67e5f))


## v0.138.5 (2026-11-09)

### Bug Fixes

- Keep to_ifc's native writer off ifcopenshell.validate and accept any PathLike in from_fem
  ([#510](https://github.com/Krande/adapy/pull/510),
  [`112d36b`](https://github.com/Krande/adapy/commit/112d36b3a3f26b71f2a1930614478c4231ed2a98))


## v0.138.4 (2026-11-09)

### Bug Fixes

- Refuse unknown FEM formats by name, share one step2glb error, drop dead code
  ([#509](https://github.com/Krande/adapy/pull/509),
  [`ee0b995`](https://github.com/Krande/adapy/commit/ee0b99570abe0711d428543eb469d2e34ec240bd))


## v0.138.3 (2026-11-09)

### Bug Fixes

- **fem**: A beam with no offset has its centroid on the node line; top of steel is flush top
  ([#508](https://github.com/Krande/adapy/pull/508),
  [`989459a`](https://github.com/Krande/adapy/commit/989459ab6ff91795896e83c0f4eeef5391f05931))


## v0.138.2 (2026-11-09)

### Bug Fixes

- **fem**: Concept loads by their own part, Code_Aster pressures and eccentric beams, faster meshing
  ([#503](https://github.com/Krande/adapy/pull/503),
  [`9856a00`](https://github.com/Krande/adapy/commit/9856a0045f5be0175e03d9da61bd16690afe145d))


## v0.138.1 (2026-11-09)

### Bug Fixes

- Require paradoc 0.12 for the report's 3D view ([#507](https://github.com/Krande/adapy/pull/507),
  [`458ca14`](https://github.com/Krande/adapy/commit/458ca141bccf37b2765e79a2586a2f62cb93043a))


## v0.138.0 (2026-11-09)

### Features

- Solver parity for Sestra, Code_Aster and CalculiX decks
  ([#502](https://github.com/Krande/adapy/pull/502),
  [`05a19d4`](https://github.com/Krande/adapy/commit/05a19d4e9bcb6fe32b2e54dc6d7ee2fed76e8915))


## v0.137.2 (2026-11-08)

### Bug Fixes

- **fem**: Carry beam justification into FEM eccentricities (GeniE flush alignment)
  ([#505](https://github.com/Krande/adapy/pull/505),
  [`d181393`](https://github.com/Krande/adapy/commit/d1813933235c6acae5dd330e2aea30a3cb58cf23))


## v0.137.1 (2026-11-08)

### Bug Fixes

- **docs**: Replace dead Code Aster links with current official and conda-forge sources
  ([#504](https://github.com/Krande/adapy/pull/504),
  [`7f94be2`](https://github.com/Krande/adapy/commit/7f94be23cf30805478941db0197691b4d59c837d))


## v0.137.0 (2026-11-06)

### Features

- **viewer**: Desktop-style UI features in core, pop-out panels, and ada desktop dev mode, remote
  servers and SSO ([#501](https://github.com/Krande/adapy/pull/501),
  [`841d262`](https://github.com/Krande/adapy/commit/841d2621926f80444d3dd9576bee03f3b956b800))


## v0.136.0 (2026-11-06)

### Features

- **fem**: Derived von Mises is the postprocessor's nodal average, with configurable averaging
  limits ([#500](https://github.com/Krande/adapy/pull/500),
  [`4d66b76`](https://github.com/Krande/adapy/commit/4d66b76bfaf92ab8299c18a06a7a0ab5b36eeca9))


## v0.135.0 (2026-11-06)

### Features

- **results**: A format-neutral FEA result via ada.from_fem_res(lazy=True) for Sesam SIN and
  Code_Aster RMED; to_fem always returns an FEAResult
  ([#498](https://github.com/Krande/adapy/pull/498),
  [`32aade1`](https://github.com/Krande/adapy/commit/32aade1d2c669e5fdf589e9eebbfcc281e6581e9))


## v0.134.0 (2026-11-06)

### Features

- **frontend**: Panel system phases 2-3, split grid, composed UI shells and staged-file cleanup
  ([#495](https://github.com/Krande/adapy/pull/495),
  [`3adf973`](https://github.com/Krande/adapy/commit/3adf97309ffb0626e672043ad2d1f0e7f6203c8a))


## v0.133.0 (2026-11-05)

### Features

- **code_aster**: Results as a Sesam SIN, a drop-in for Sestra's; read MED cell fields in MED's own
  layout ([#497](https://github.com/Krande/adapy/pull/497),
  [`c91a2d0`](https://github.com/Krande/adapy/commit/c91a2d0b6fa97cbfac8417e7b3c9b9f5afec7147))


## v0.132.0 (2026-11-05)

### Chores

- **frontend**: Layout snapshot comparison scripts
  ([#490](https://github.com/Krande/adapy/pull/490),
  [`6db55b7`](https://github.com/Krande/adapy/commit/6db55b7d9bef8049d59a60dd3529d94c3e1a572b))

### Features

- **frontend**: Panel registry, layout host and undockable classic panels (panel system phases 0-2a)
  ([#491](https://github.com/Krande/adapy/pull/491),
  [`3f95162`](https://github.com/Krande/adapy/commit/3f951623f56cd21a4c19cd6304d72ed43ab20620))


## v0.131.0 (2026-11-04)

### Features

- **cellbuilder**: Per-group visibility, colour and build switch; Sesam, Code_Aster and topology
  fixes ([#487](https://github.com/Krande/adapy/pull/487),
  [`b020656`](https://github.com/Krande/adapy/commit/b020656453a63bbab28cbce4a87f5bdd077e3b44))


## v0.130.0 (2026-11-04)

### Features

- **jobs,sweeps**: Extend a running job's time limit, re-queue failed sweep items, per-worker sweep
  toast ([#482](https://github.com/Krande/adapy/pull/482),
  [`ef36966`](https://github.com/Krande/adapy/commit/ef3696604703d1c2b01b95a1a0d7aabbee00be1c))


## v0.129.1 (2026-11-02)

### Bug Fixes

- **viewer**: Beam-solid edges for every format, WebGPU renderer in the single-file viewer
  ([#481](https://github.com/Krande/adapy/pull/481),
  [`e6558cc`](https://github.com/Krande/adapy/commit/e6558cc5d6c1b43f165c7538e33830bb15a3cb33))


## v0.129.0 (2026-11-01)

### Features

- Smooth FEA transient playback with recorded frames, beam-solid rotation and edges
  ([#480](https://github.com/Krande/adapy/pull/480),
  [`7e3b9b0`](https://github.com/Krande/adapy/commit/7e3b9b0fcf16d08930f28cdc7995c9e000c58da7))


## v0.128.0 (2026-10-31)

### Features

- **dev**: Wdev serves current adacpp wasm, the WebGPU renderer included
  ([#479](https://github.com/Krande/adapy/pull/479),
  [`ddb5e06`](https://github.com/Krande/adapy/commit/ddb5e066598edd7d6d6833269e1668c9e1515330))


## v0.127.0 (2026-10-31)

### Features

- Provider data in one admin-run store read through grants, element-level apply-changes, parallel
  multi-target sweeps ([#475](https://github.com/Krande/adapy/pull/475),
  [`f564a3c`](https://github.com/Krande/adapy/commit/f564a3c819bf1cbf922e99489a0f98e0bb072ce7))


## v0.126.0 (2026-10-31)

### Features

- Plugin API 1.11: the unpainted FEA model's colour; labels cut whole at section planes
  ([#478](https://github.com/Krande/adapy/pull/478),
  [`fe79dd1`](https://github.com/Krande/adapy/commit/fe79dd1b9cb5dd171cda73dca3a2740a47f0ed24))


## v0.125.0 (2026-10-31)

### Features

- Installed viewer bundles, selectable with --viewer / ADA_VIEWER_BUNDLE
  ([#477](https://github.com/Krande/adapy/pull/477),
  [`ef8952f`](https://github.com/Krande/adapy/commit/ef8952fe972925b6ec9fe40f810bc9a3dd416e02))


## v0.124.0 (2026-10-31)

### Features

- View verbs for plugins: undeformed shape, camera framing, face search
  ([#476](https://github.com/Krande/adapy/pull/476),
  [`b967c9a`](https://github.com/Krande/adapy/commit/b967c9ac894359e17274f572c80bec1c6c83fd89))


## v0.123.0 (2026-10-30)

### Features

- WebGPU renderer in Ada Studio, renderer-neutral plugin scene verbs, FEA viewer and worker fixes
  ([#473](https://github.com/Krande/adapy/pull/473),
  [`1cdbfe0`](https://github.com/Krande/adapy/commit/1cdbfe0902b1a273853814cfdb1ea33cfda13128))


## v0.122.1 (2026-10-30)

### Bug Fixes

- **fea**: Stream a compact FEA manifest, decode while downloading, show the mesh first
  ([#474](https://github.com/Krande/adapy/pull/474),
  [`4ba35b2`](https://github.com/Krande/adapy/commit/4ba35b228583af31c1dd97901b893c8dffa11118))


## v0.122.0 (2026-10-29)

### Features

- Viewer box requests by site, export options and valid IFC, attribute/relation seams, streamed SIN
  compare (folds #469, #470, #471) ([#472](https://github.com/Krande/adapy/pull/472),
  [`4b986d6`](https://github.com/Krande/adapy/commit/4b986d64ce4fcbcea78a4059175efb477c7cd04b))


## v0.121.1 (2026-10-27)

### Bug Fixes

- **viewer**: Key scans no longer leave NATS consumers behind
  ([#468](https://github.com/Krande/adapy/pull/468),
  [`57bd345`](https://github.com/Krande/adapy/commit/57bd3452dc56bd0821fdd1fabb1f904a54b0ff2b))


## v0.121.0 (2026-10-27)

### Features

- FEA results in the CLI, colour scale over what is shown, optional 3D-mouse roll
  ([#467](https://github.com/Krande/adapy/pull/467),
  [`5563d7e`](https://github.com/Krande/adapy/commit/5563d7e51a5c64ad8bb4243e8b81f16ef8b3cf16))


## v0.120.1 (2026-10-27)

### Bug Fixes

- Ada.__version__ honours ADAPY_VERSION and reads pyproject off a source copy
  ([#466](https://github.com/Krande/adapy/pull/466),
  [`99d06e2`](https://github.com/Krande/adapy/commit/99d06e282cd97981d26891973bfeab2d4f8ebe62))


## v0.120.0 (2026-10-26)

### Features

- Sesam superelement assemblies, faster SIN reading, and FEAResult.show() streaming over the
  websocket ([#465](https://github.com/Krande/adapy/pull/465),
  [`27feeb4`](https://github.com/Krande/adapy/commit/27feeb43f1d158e5e136df2ae588879578c6fa0e))


## v0.119.1 (2026-10-26)

### Bug Fixes

- **curves, beams**: Bends around a straight-run point, closed-path sweeps, profile vertices, and a
  lost closing corner ([#463](https://github.com/Krande/adapy/pull/463),
  [`ac2c400`](https://github.com/Krande/adapy/commit/ac2c40057bc2565a283b595bc67466527fe96979))


## v0.119.0 (2026-10-24)

### Features

- A core convex-contact clash checker, measured by adacpp
  ([#457](https://github.com/Krande/adapy/pull/457),
  [`5a2969e`](https://github.com/Krande/adapy/commit/5a2969e32096b3865606fbd5112c08dec959b753))


## v0.118.3 (2026-10-19)

### Bug Fixes

- **gxml**: Write CIRCULAR sections instead of dangling section_ref
  ([#462](https://github.com/Krande/adapy/pull/462),
  [`b2d689b`](https://github.com/Krande/adapy/commit/b2d689bd549cf194ead26f6cc8c1df2204631daa))


## v0.118.2 (2026-10-19)

### Bug Fixes

- **fem**: Read a shell surface side one way in every writer, so SNEG is not written as SPOS
  ([#461](https://github.com/Krande/adapy/pull/461),
  [`1edb813`](https://github.com/Krande/adapy/commit/1edb8133b23497e818d9af4975247678de0e323d))


## v0.118.1 (2026-10-19)

### Bug Fixes

- **verification**: Show the adapy version on the report's first page
  ([#459](https://github.com/Krande/adapy/pull/459),
  [`f806430`](https://github.com/Krande/adapy/commit/f80643099220fbd658882ba4b8eca2d4843c52d1))


## v0.118.0 (2026-10-16)

### Features

- Membrane, truss and cable FEM theories, fluid cavities and ada.drawings
  ([#458](https://github.com/Krande/adapy/pull/458),
  [`6b66c62`](https://github.com/Krande/adapy/commit/6b66c628105e5165f9d72d18fc3b2816d6a141ca))


## v0.117.0 (2026-10-15)

### Features

- **search**: Attribute search window, exclusions, merged and mesh exports with a per-hit gallery;
  FEM concepts ([#456](https://github.com/Krande/adapy/pull/456),
  [`1232487`](https://github.com/Krande/adapy/commit/12324875b4392b0adcf1d99d252b0cb4d5458c00))


## v0.116.0 (2026-10-12)

### Features

- Provider sweeps, attribute index and search, search-result IFC export, Database admin
  ([#455](https://github.com/Krande/adapy/pull/455),
  [`d5e23e3`](https://github.com/Krande/adapy/commit/d5e23e3196696fae963a827d64a0d5a74d971980))


## v0.115.2 (2026-10-09)

### Bug Fixes

- **calculix,code_aster**: Correct beam sections, every step and load, load cases, prescribed
  displacements, named solver failures ([#449](https://github.com/Krande/adapy/pull/449),
  [`f1aab89`](https://github.com/Krande/adapy/commit/f1aab89250b99564b9d9e002db5812be4ac0e947))


## v0.115.1 (2026-10-09)

### Bug Fixes

- The docs image copies the meshing figures' script; PRs build the docs image
  ([#451](https://github.com/Krande/adapy/pull/451),
  [`476c996`](https://github.com/Krande/adapy/commit/476c996189fbdc1f5ddf35e5f77ea322ca1847f6))


## v0.115.0 (2026-10-09)

### Features

- Mesh overrides that conform to their neighbours; merge_coincident and mass-cog fixes; licence-safe
  doc builds ([#450](https://github.com/Krande/adapy/pull/450),
  [`0d7484b`](https://github.com/Krande/adapy/commit/0d7484b7441c75e98530efbdd46c040b36aafe70))


## v0.114.0 (2026-10-09)

### Features

- Per-token CLI revocation, provider schedules and change checks, External Models retired, no npm
  workspaces ([#447](https://github.com/Krande/adapy/pull/447),
  [`13b01e5`](https://github.com/Krande/adapy/commit/13b01e513f8396415d54e4be448b819981b7e099))


## v0.113.1 (2026-10-09)

### Bug Fixes

- **fem**: Fea_execute_dir runs, multi-part models keep supports and loads, Code_Aster concept names
  ([#443](https://github.com/Krande/adapy/pull/443),
  [`2b9b549`](https://github.com/Krande/adapy/commit/2b9b549f1117e14ad26a513b442ed9dceaa5cf0e))


## v0.113.0 (2026-10-09)

### Features

- **sesam**: Read a SIN's superelement hierarchy and open a chosen superelement
  ([#444](https://github.com/Krande/adapy/pull/444),
  [`0c7769d`](https://github.com/Krande/adapy/commit/0c7769d95d89b70ddd93904a9dd4d193ddc44d99))


## v0.112.0 (2026-10-09)

### Chores

- **test**: Neutral test data -- no local paths, user or host names
  ([#446](https://github.com/Krande/adapy/pull/446),
  [`e0b475e`](https://github.com/Krande/adapy/commit/e0b475e9de6f0692c3e3ef4af44f46ef1c0d2eae))

### Features

- Native STEP/IFC->GLB in the browser across several workers
  ([#445](https://github.com/Krande/adapy/pull/445),
  [`638bdcc`](https://github.com/Krande/adapy/commit/638bdcc4cdb5186b78c65a2fbfa0672ad7654b00))


## v0.111.0 (2026-10-09)

### Features

- **gxml**: GeniE supports, concept loads to FE, binary ACIS workspaces, and plates that round-trip
  ([#435](https://github.com/Krande/adapy/pull/435),
  [`ba3b4bc`](https://github.com/Krande/adapy/commit/ba3b4bcfd5b15231a4b093fd7f4f23fa24bcad8b))


## v0.110.0 (2026-10-08)

### Features

- Scene tree menu and visibility, sets edited in the tree, provider display names, empty-build
  answers, one audit issue per failure ([#442](https://github.com/Krande/adapy/pull/442),
  [`1600e98`](https://github.com/Krande/adapy/commit/1600e98881488b3277b35ab1a432e6cf9457a5f1))


## v0.109.0 (2026-10-08)

### Features

- Abaqus results through a versioned SQLite schema, and a repo tidy-up
  ([#441](https://github.com/Krande/adapy/pull/441),
  [`a7fe091`](https://github.com/Krande/adapy/commit/a7fe091d9749328dbdbb3e2aa84328bc711d2f38))


## v0.108.0 (2026-10-08)

### Features

- **viewer**: Model properties in their own colours, never the default result, read from the model's
  own scope ([#433](https://github.com/Krande/adapy/pull/433),
  [`b213d9e`](https://github.com/Krande/adapy/commit/b213d9ed45cf7fff334a1a2e610cd0b496dc124f))


## v0.107.3 (2026-10-08)

### Bug Fixes

- **sesam**: Key the results mesh by internal numbers, show external ones
  ([#432](https://github.com/Krande/adapy/pull/432),
  [`403612e`](https://github.com/Krande/adapy/commit/403612eb03b6eca170106c77e92f7b8ea7735dd6))


## v0.107.2 (2026-10-08)

### Bug Fixes

- **sections**: Torsion constants, torsion moduli and shear centres match GeniE (flat bar Ix was 58x
  high) ([#440](https://github.com/Krande/adapy/pull/440),
  [`f9dc389`](https://github.com/Krande/adapy/commit/f9dc3896649fa7bf247b1f3ecc41cb7131e390e4))


## v0.107.1 (2026-10-07)

### Bug Fixes

- **sections**: Shear areas and static moments match GeniE (IPE300 Sharz was 4x low)
  ([#437](https://github.com/Krande/adapy/pull/437),
  [`d3337f4`](https://github.com/Krande/adapy/commit/d3337f4b32180b924c3a665ee4bd16ecb9961b25))

### Chores

- Move the docs site to Zensical, add architecture, Ada Studio and procedural modelling pages
  ([#439](https://github.com/Krande/adapy/pull/439),
  [`e1e4381`](https://github.com/Krande/adapy/commit/e1e4381bee44ed64cb804d3622cd464b604f97f6))


## v0.107.0 (2026-10-07)

### Features

- **assets**: Sources tab follow-ups -- one Options panel, Load set asks first, leaf counts, one
  error toast; retire the External models panel ([#438](https://github.com/Krande/adapy/pull/438),
  [`104d41a`](https://github.com/Krande/adapy/commit/104d41a01b2e8788d051fbfdf265ee4499443c8c))


## v0.106.0 (2026-10-07)

### Features

- OpenCourant explicit dynamics format, time-history playback and animation export
  ([#436](https://github.com/Krande/adapy/pull/436),
  [`eb6a696`](https://github.com/Krande/adapy/commit/eb6a69636e017183ae105d120e2a9c55c9f094b9))


## v0.105.0 (2026-10-05)

### Features

- **assets**: Tree sets and provider options in the Sources tab
  ([#431](https://github.com/Krande/adapy/pull/431),
  [`ec6b2fe`](https://github.com/Krande/adapy/commit/ec6b2feca61aa50837b82759e6e56fbe453ebf00))


## v0.104.0 (2026-10-05)

### Features

- Recheck audit issues and close them when fixed; send the bearer token for asset GLB loads
  ([#430](https://github.com/Krande/adapy/pull/430),
  [`f6f4152`](https://github.com/Krande/adapy/commit/f6f415253ec6ce47e8647309bcfd2de87be0a9b3))


## v0.103.0 (2026-10-03)

### Features

- Rename the frontend to Ada Studio; ADA = Advanced Design & Analysis
  ([#429](https://github.com/Krande/adapy/pull/429),
  [`aa1a9e7`](https://github.com/Krande/adapy/commit/aa1a9e75a585731bb0259d484fab15d752582ada))


## v0.102.0 (2026-10-02)

### Features

- **clash**: Selectable clash checkers, saved groups as clash targets, a geometry-provider choice,
  and a geometry roll-up for the asset tree ([#428](https://github.com/Krande/adapy/pull/428),
  [`05cd8ce`](https://github.com/Krande/adapy/commit/05cd8ce35250ffab4d85c2c32ee0bc02e672fef7))


## v0.101.0 (2026-10-02)

### Features

- Code_Aster 3D_SI and Sesam solids; configurable beam-end support; security fixes; docs cleanup
  ([#426](https://github.com/Krande/adapy/pull/426),
  [`b303b9a`](https://github.com/Krande/adapy/commit/b303b9ab68b73f1a65e02b306664ae7cb5c51cb0))


## v0.100.0 (2026-10-01)

### Features

- Provider collections per scope, request and rescan from the browser, and a redrawn asset tree
  ([#421](https://github.com/Krande/adapy/pull/421),
  [`2c5c20e`](https://github.com/Krande/adapy/commit/2c5c20ebbcaeeff91db1cf4f5f96495982d2675d))


## v0.99.0 (2026-10-01)

### Features

- **viewer**: A local viewer can be stopped from its page, a deployment never
  ([#425](https://github.com/Krande/adapy/pull/425),
  [`38dc313`](https://github.com/Krande/adapy/commit/38dc3131ad5be1e1c0246d9e8f7359f6715c3270))


## v0.98.0 (2026-10-01)

### Features

- Cache Abaqus/Sestra mode shapes and modal mass in the FEA verification report
  ([#422](https://github.com/Krande/adapy/pull/422),
  [`b3ca006`](https://github.com/Krande/adapy/commit/b3ca00668530e1eac239349561a9f0b27cfb8fbd))


## v0.97.0 (2026-10-01)

### Features

- Support ifcopenshell 0.9 alongside 0.8 ([#423](https://github.com/Krande/adapy/pull/423),
  [`915c834`](https://github.com/Krande/adapy/commit/915c834d498e4e49c78dfb101d7f08e636421764))


## v0.96.0 (2026-09-30)

### Features

- **gxml**: Read GeniE concept loads, and fix four GeniE round-trip defects
  ([#420](https://github.com/Krande/adapy/pull/420),
  [`f058e54`](https://github.com/Krande/adapy/commit/f058e54c608cf2e80089b14c11efa71cfa9f508a))


## v0.95.3 (2026-09-30)

### Bug Fixes

- **sesam**: Read type blocks whose header records a grown table; bake chosen steps with progress
  ([#424](https://github.com/Krande/adapy/pull/424),
  [`fe65d00`](https://github.com/Krande/adapy/commit/fe65d00de26b7ec239852ea32cddece24b443214))


## v0.95.2 (2026-09-28)

### Bug Fixes

- FEA report — fix Windows build and wrong Sesam/Abaqus results, add DOCX/PDF downloads and per-view
  3D state ([#415](https://github.com/Krande/adapy/pull/415),
  [`275c79d`](https://github.com/Krande/adapy/commit/275c79d3fe177fa0de13f72ee90dba0e0e5380cf))


## v0.95.1 (2026-09-28)

### Bug Fixes

- **sesam**: Superpose combinations with complex basic cases and phase angles
  ([#418](https://github.com/Krande/adapy/pull/418),
  [`217e486`](https://github.com/Krande/adapy/commit/217e4866466a39a11a8710891b69524e96714ac9))


## v0.95.0 (2026-09-28)

### Features

- Address a clash check by published asset node ([#416](https://github.com/Krande/adapy/pull/416),
  [`d8cad15`](https://github.com/Krande/adapy/commit/d8cad15ebc05126cb856cad7bcfda71e26d00196))


## v0.94.1 (2026-09-28)

### Bug Fixes

- One rigid placement convention, pinned beam ends that rotate, and curve/rigid-link supports
  ([#417](https://github.com/Krande/adapy/pull/417),
  [`3b9b11a`](https://github.com/Krande/adapy/commit/3b9b11a76b3c55ff2617bcdbf5b1b8a249335a0a))


## v0.94.0 (2026-09-28)

### Chores

- Plate results in the verification report, a per-mode appendix, and FEM PR tests on Linux + Windows
  ([#411](https://github.com/Krande/adapy/pull/411),
  [`b30f8f6`](https://github.com/Krande/adapy/commit/b30f8f65de17fdc770c615e576dc737add0ac432))

### Features

- **fem**: Concept constraints become boundary conditions, and a moved or rotated part meshes where
  it is ([#414](https://github.com/Krande/adapy/pull/414),
  [`dd7c8d4`](https://github.com/Krande/adapy/commit/dd7c8d475c43f42e36aac8298500aa8094b04362))


## v0.93.1 (2026-09-27)

### Bug Fixes

- **gxml, sat**: An HP section keeps its flange on read, and a plate outline keeps its start vertex
  through the SAT ([#406](https://github.com/Krande/adapy/pull/406),
  [`53b6b9d`](https://github.com/Krande/adapy/commit/53b6b9d3e9c366db030d725e6537874896aadd14))


## v0.93.0 (2026-09-27)

### Features

- **sesam**: Read BNDISPL and BEUSLO, so a settlement and a pressure survive the way back
  ([#408](https://github.com/Krande/adapy/pull/408),
  [`1ec5167`](https://github.com/Krande/adapy/commit/1ec516746c738581316a7eb0cf73e5f3d3b8a0a0))


## v0.92.0 (2026-09-27)

### Features

- Fold the FEA format work into one, drop the Abaqus/CAE stack, and verify plates through decks
  ([#407](https://github.com/Krande/adapy/pull/407),
  [`eae9066`](https://github.com/Krande/adapy/commit/eae906610fc80675f9c1b66c06328d765efa2a2f))


## v0.91.1 (2026-09-26)

### Bug Fixes

- **fem**: A *Tie's dependent side is the one the deck names first, and four quiet constraint drops
  ([#393](https://github.com/Krande/adapy/pull/393),
  [`b21c4d3`](https://github.com/Krande/adapy/commit/b21c4d35b65df0e77df0ee312d9d5fa1586bd9cd))


## v0.91.0 (2026-09-26)

### Features

- Concept objects from a provider, and a clash check that starts from a node
  ([#397](https://github.com/Krande/adapy/pull/397),
  [`7062524`](https://github.com/Krande/adapy/commit/706252468fc493362d4920232f0742c15a825f97))


## v0.90.0 (2026-09-26)

### Features

- **abaqus**: One grammar for reading and writing; full round-trip coverage, Abaqus and Sesam
  ([#386](https://github.com/Krande/adapy/pull/386),
  [`f950c6d`](https://github.com/Krande/adapy/commit/f950c6dad67eaa0b10aa2e992180f6218881fc79))


## v0.89.0 (2026-09-26)

### Features

- RegisterAssetTreeClient ([#392](https://github.com/Krande/adapy/pull/392),
  [`b4782a4`](https://github.com/Krande/adapy/commit/b4782a42162fa3ce74029e9d353c8b6fce917d00))


## v0.88.0 (2026-09-25)

### Features

- Read an IFC's members natively for a clash check
  ([#391](https://github.com/Krande/adapy/pull/391),
  [`2f5f0b3`](https://github.com/Krande/adapy/commit/2f5f0b33c430d366d0218c745c9e722bc5a0b448))


## v0.87.0 (2026-09-24)

### Features

- STEP import scale/transform/rotate on either kernel
  ([#389](https://github.com/Krande/adapy/pull/389),
  [`a1fc214`](https://github.com/Krande/adapy/commit/a1fc214e63c3906e3a5803c453774e2e1189954c))


## v0.86.2 (2026-09-24)

### Bug Fixes

- **cad**: Kernel parity in CI — construction verbs without xfails, both kernels in one env, adacpp
  by default ([#385](https://github.com/Krande/adapy/pull/385),
  [`4335b5e`](https://github.com/Krande/adapy/commit/4335b5ee0438042969f26b9ada5f76fbb2152f4d))


## v0.86.1 (2026-09-24)

### Bug Fixes

- **ci**: Test the conda package the way conda-forge does; gates read the installed package
  ([#390](https://github.com/Krande/adapy/pull/390),
  [`dcdacb1`](https://github.com/Krande/adapy/commit/dcdacb1c2579bf313c9d633283d8bf6a1d584dda))


## v0.86.0 (2026-09-23)

### Features

- **fem**: Report what a conversion could not carry across
  ([#388](https://github.com/Krande/adapy/pull/388),
  [`9edf48a`](https://github.com/Krande/adapy/commit/9edf48a5a406a673bf243243ab89f01ef11488a0))


## v0.85.0 (2026-09-23)

### Features

- Scene > Clashes tab — identify, type and group a model's joints
  ([#384](https://github.com/Krande/adapy/pull/384),
  [`ba99196`](https://github.com/Krande/adapy/commit/ba991962bb291b86df734446dc5c52c9ef183b82))


## v0.84.3 (2026-09-23)

### Bug Fixes

- Per-worker result pipes so a killed pool worker can't wedge the rest
  ([#387](https://github.com/Krande/adapy/pull/387),
  [`a2492c5`](https://github.com/Krande/adapy/commit/a2492c5fbec81eb23c07bf5f6d3b5fa8cde26748))


## v0.84.2 (2026-09-23)

### Bug Fixes

- **abaqus**: Stop a section-name capture from swallowing the rest of the deck
  ([#383](https://github.com/Krande/adapy/pull/383),
  [`7fec628`](https://github.com/Krande/adapy/commit/7fec6280f134e45a92b83dcefe07e9186c0dfa41))


## v0.84.1 (2026-09-23)

### Bug Fixes

- **cad**: Stop de-duplicating adacpp edges on a placement-blind identity
  ([#382](https://github.com/Krande/adapy/pull/382),
  [`b9a3b42`](https://github.com/Krande/adapy/commit/b9a3b42678da3fb13ae4a75505b1b95e11c15d58))


## v0.84.0 (2026-09-23)

### Features

- Asset publish/unpublish surface, change feed and the IFC sweep
  ([#380](https://github.com/Krande/adapy/pull/380),
  [`19ffc9a`](https://github.com/Krande/adapy/commit/19ffc9ae13b22230f8eef598f2a4e2363297a2ca))


## v0.83.0 (2026-09-22)

### Features

- **cli**: Ada convert reaches every format adapy can write
  ([#379](https://github.com/Krande/adapy/pull/379),
  [`987d5e5`](https://github.com/Krande/adapy/commit/987d5e5b0438c0d730168ca7e494a1ea424a77c9))


## v0.82.0 (2026-09-22)

### Features

- Asset delivery kinds, on-demand builds and the core IFC provider
  ([#378](https://github.com/Krande/adapy/pull/378),
  [`3d295e6`](https://github.com/Krande/adapy/commit/3d295e60d06b9598cff36b72e46337a28d565637))


## v0.81.3 (2026-09-22)

### Bug Fixes

- **mesh**: Keep masses, eccentricities and hinges when a mesh is packed or merged
  ([#376](https://github.com/Krande/adapy/pull/376),
  [`c306466`](https://github.com/Krande/adapy/commit/c30646611d9ba13ea64581fa245d92954987384e))


## v0.81.2 (2026-09-22)

### Bug Fixes

- **fem**: Resolve an element surface to the face it names, not every node
  ([#375](https://github.com/Krande/adapy/pull/375),
  [`b752a72`](https://github.com/Krande/adapy/commit/b752a726115c5b7265701e2cb24d55c6dffc0b24))


## v0.81.1 (2026-09-22)

### Bug Fixes

- **fem**: Write a Sesam superelement Presel and Sestra accept
  ([#374](https://github.com/Krande/adapy/pull/374),
  [`02d7440`](https://github.com/Krande/adapy/commit/02d74400a309dc5ecc1ad886d762dbddc163887d))


## v0.81.0 (2026-09-22)

### Features

- Asset browser tab shell and Assets tab on the published provider
  ([#377](https://github.com/Krande/adapy/pull/377),
  [`3f8084c`](https://github.com/Krande/adapy/commit/3f8084c7f8f81dad02dea1585e1e4d27a8de6875))


## v0.80.1 (2026-09-22)

### Bug Fixes

- **viewer**: Take the adacpp wasm base that ships adacpp_extrude, and fail the image build without
  it ([#373](https://github.com/Krande/adapy/pull/373),
  [`4ebc87b`](https://github.com/Krande/adapy/commit/4ebc87b986788cd0f21f832dc0f5c0359cf43154))


## v0.80.0 (2026-09-22)

### Chores

- Move backend-agnostic modules out of ada.occ ([#372](https://github.com/Krande/adapy/pull/372),
  [`382ed72`](https://github.com/Krande/adapy/commit/382ed7276a1e1017f7e115750e004744ec186e6f))

### Features

- **fem**: Beam solids on one shared extrusion core (supersedes #365, #368)
  ([#370](https://github.com/Krande/adapy/pull/370),
  [`115b2c0`](https://github.com/Krande/adapy/commit/115b2c0984b82a4f17f0de509d1bd1a4d7eda0a2))


## v0.79.0 (2026-09-21)

### Features

- Core asset store — grammar, provider contract and browser routes
  ([#371](https://github.com/Krande/adapy/pull/371),
  [`0c7fca4`](https://github.com/Krande/adapy/commit/0c7fca43b2ec0865501e5c2d294d995344f3d898))


## v0.78.0 (2026-09-21)

### Features

- Native IFC->GLB subset streaming via include_guids
  ([#369](https://github.com/Krande/adapy/pull/369),
  [`f2e3dac`](https://github.com/Krande/adapy/commit/f2e3dac5c6651bf2f2698cfb0454b5633aa79304))


## v0.77.0 (2026-09-21)

### Features

- **fem**: Write beam end eccentricities as GECCEN, and a sections-and-offsets deck
  ([#366](https://github.com/Krande/adapy/pull/366),
  [`02c24e4`](https://github.com/Krande/adapy/commit/02c24e40d2cdcf9249071efa9ec1f4ad25a28c65))


## v0.76.0 (2026-09-21)

### Features

- **perf,api**: Placement.is_identity without building a placement to compare against
  ([#367](https://github.com/Krande/adapy/pull/367),
  [`2b1451a`](https://github.com/Krande/adapy/commit/2b1451a3d7165d86750b004a70ea9babc234e9d8))


## v0.75.2 (2026-09-18)

### Bug Fixes

- **worker**: Report elapsed time, not the wall clock, without a pool
  ([#364](https://github.com/Krande/adapy/pull/364),
  [`180a784`](https://github.com/Krande/adapy/commit/180a78479b0adbf3bbcd73447f00aae32588b3e4))


## v0.75.1 (2026-09-18)

### Bug Fixes

- **fem**: Give adapy one native node ordering, and permute per format
  ([#362](https://github.com/Krande/adapy/pull/362),
  [`c08feb3`](https://github.com/Krande/adapy/commit/c08feb3526708a8c806569d8db8949e470d7342b))


## v0.75.0 (2026-09-17)

### Features

- Buildable circular/tapered/torus solids, a generic external-model mirror seam, and a findable
  model list ([#358](https://github.com/Krande/adapy/pull/358),
  [`704d5b2`](https://github.com/Krande/adapy/commit/704d5b2cfe81c168f1337da7dddc533f996ec30a))


## v0.74.0 (2026-09-17)

### Features

- **viewer**: Show FEM constraints in the Scene > FEM tab
  ([#361](https://github.com/Krande/adapy/pull/361),
  [`2e80bb0`](https://github.com/Krande/adapy/commit/2e80bb01fb16635fec66cf49b3918701380d9536))


## v0.73.0 (2026-09-17)

### Features

- **sesam**: Write shell-to-solid coupling as BLDEP
  ([#360](https://github.com/Krande/adapy/pull/360),
  [`664f241`](https://github.com/Krande/adapy/commit/664f24136c3d5b0e5558c6b3d6e4a33d165afd57))


## v0.72.0 (2026-09-17)

### Features

- **sesam**: Make the writer linear in mesh size and stream to file
  ([#359](https://github.com/Krande/adapy/pull/359),
  [`15ec4d0`](https://github.com/Krande/adapy/commit/15ec4d083295e0eb153ae613c4270ebd981c90f0))


## v0.71.1 (2026-09-15)

### Bug Fixes

- **fem**: Read the line forces of beams RDPOINTS does not list
  ([#357](https://github.com/Krande/adapy/pull/357),
  [`1adcb20`](https://github.com/Krande/adapy/commit/1adcb20aa66d8115ee9b9dd633b15c4be625c5f5))


## v0.71.0 (2026-09-15)

### Chores

- **release**: Queue the release job instead of cancelling it
  ([#356](https://github.com/Krande/adapy/pull/356),
  [`8a5befc`](https://github.com/Krande/adapy/commit/8a5befc02db8755053bfbb6dec5d140e29585486))

### Features

- **viewer,admin**: A plugin can declare the file kinds it renders, and admin tables get resizable
  columns ([#355](https://github.com/Krande/adapy/pull/355),
  [`26cf5f3`](https://github.com/Krande/adapy/commit/26cf5f31caef58dd8f7c73a530bfe7a289e23e72))


## v0.70.5 (2026-09-13)

### Bug Fixes

- **fem,gxml**: Four audit-sweep defects, and springs become elements
  ([#354](https://github.com/Krande/adapy/pull/354),
  [`bdf8b3f`](https://github.com/Krande/adapy/commit/bdf8b3f3e3473fe61ca2b1ff236eb5ceeff55388))


## v0.70.4 (2026-09-13)

### Bug Fixes

- **geom**: Fuse a boundary arc a SAT loop split at a vertex that turns nothing
  ([#353](https://github.com/Krande/adapy/pull/353),
  [`b0090e9`](https://github.com/Krande/adapy/commit/b0090e9225c6830c41f825b221d202a22afeb1ab))


## v0.70.3 (2026-09-13)

### Bug Fixes

- Stop stored-model loads hanging on an unreachable object store, and fix the load metrics
  ([#352](https://github.com/Krande/adapy/pull/352),
  [`77d2fb7`](https://github.com/Krande/adapy/commit/77d2fb7b40b55b8731079871e7ee0475667b73be))


## v0.70.2 (2026-09-13)

### Bug Fixes

- **worker**: Retry a job-status report the API could not record
  ([#351](https://github.com/Krande/adapy/pull/351),
  [`efd8332`](https://github.com/Krande/adapy/commit/efd8332334281a72df4479486cf5d110ed53c74b))


## v0.70.1 (2026-09-12)

### Bug Fixes

- Derive the worker's misroute exemptions from the format registry
  ([#350](https://github.com/Krande/adapy/pull/350),
  [`899da06`](https://github.com/Krande/adapy/commit/899da0656f1f3431e560880907d34fd9f5061a3c))


## v0.70.0 (2026-09-12)

### Features

- Job transport, a viewer runtime, websocket load, and the large files split into modules
  ([#349](https://github.com/Krande/adapy/pull/349),
  [`607d4d6`](https://github.com/Krande/adapy/commit/607d4d60a2702d9afe106affc171727bf1a0d263))


## v0.69.0 (2026-09-11)

### Features

- A model session, the REST app on routers, and the first websocket save verb
  ([#348](https://github.com/Krande/adapy/pull/348),
  [`b167e16`](https://github.com/Krande/adapy/commit/b167e16559b6047381e472a7e6812f0339956ce8))

- Genie workspace (gnx) export, and in-process plugin listing without a queue
  ([#345](https://github.com/Krande/adapy/pull/345),
  [`190fe89`](https://github.com/Krande/adapy/commit/190fe898df2de67f744aac5a46133f45d069698b))

- Websocket request correlation, REST route seams, and the folded viewer fixes
  ([#347](https://github.com/Krande/adapy/pull/347),
  [`4f5c2ae`](https://github.com/Krande/adapy/commit/4f5c2ae26bf62a772fe086051c23d5db64d9ef8f))


## v0.68.0 (2026-09-09)

### Features

- **sesam**: SIN result fields, load combinations, units, and viewer rendering
  ([#326](https://github.com/Krande/adapy/pull/326),
  [`028790e`](https://github.com/Krande/adapy/commit/028790ef8fa3b8576b8ad248b1087fcab48053c2))


## v0.67.1 (2026-09-09)

### Bug Fixes

- **packaging**: Ship the REST migrations, and build the conda package in CI so a gap like that is
  visible ([#335](https://github.com/Krande/adapy/pull/335),
  [`ef46490`](https://github.com/Krande/adapy/commit/ef46490a8e5e220c0944dd38f20ab3487005b23a))


## v0.67.0 (2026-09-09)

### Features

- Source-node write route, plugin-job cron, admin job cancel, named CI bots
  ([#330](https://github.com/Krande/adapy/pull/330),
  [`939c777`](https://github.com/Krande/adapy/commit/939c77769e6bce1fe7360473841e8c170272d6fb))


## v0.66.0 (2026-09-09)

### Features

- **dexpi**: DEXPI P&ID in, routed 3D model out ([#334](https://github.com/Krande/adapy/pull/334),
  [`acce165`](https://github.com/Krande/adapy/commit/acce165b6abd843913490acff2b302519f90cae7))


## v0.65.0 (2026-09-09)

### Features

- **viewer**: A transport-neutral seam for the Stats panel, so local models populate it
  ([#333](https://github.com/Krande/adapy/pull/333),
  [`6b35c77`](https://github.com/Krande/adapy/commit/6b35c77ebfb88a0556d563c6ae6889cb877f3769))


## v0.64.2 (2026-09-09)

### Bug Fixes

- **rest**: Guard against jobs dispatching against an unfinished upload
  ([#331](https://github.com/Krande/adapy/pull/331),
  [`6cdb41c`](https://github.com/Krande/adapy/commit/6cdb41ccc41c61737c58669af6b3c828cc1a98a2))


## v0.64.1 (2026-09-05)

### Bug Fixes

- **source-nodes**: Key rows by the scope prefix, not the dataclass repr
  ([#329](https://github.com/Krande/adapy/pull/329),
  [`a923512`](https://github.com/Krande/adapy/commit/a9235128a85139695150084487c6925e564dce8a))


## v0.64.0 (2026-09-04)

### Features

- **source-nodes**: Record when each node of an external source last changed
  ([#328](https://github.com/Krande/adapy/pull/328),
  [`959a1a6`](https://github.com/Krande/adapy/commit/959a1a626f83620d5b4764ef0135668a067547c5))


## v0.63.0 (2026-09-04)

### Features

- **external-models**: Let a provider expose more than one version of a model
  ([#327](https://github.com/Krande/adapy/pull/327),
  [`4c3bb7e`](https://github.com/Krande/adapy/commit/4c3bb7eedcf3a3bfbd9e56cd30fcdc7e0e55f9b8))


## v0.62.5 (2026-09-03)

### Bug Fixes

- **occ**: Stop a degenerate boundary arc from deleting a curved plate
  ([#324](https://github.com/Krande/adapy/pull/324),
  [`c8df2cf`](https://github.com/Krande/adapy/commit/c8df2cf4d536cfacd423c2723e2588c23b81e433))


## v0.62.4 (2026-09-03)

### Bug Fixes

- **frontend**: Bound-collection display, timezone rendering, and a switch-user control
  ([#323](https://github.com/Krande/adapy/pull/323),
  [`fd5cab7`](https://github.com/Krande/adapy/commit/fd5cab7844c0a6b2c90d15ca39bd0d9ea0dbeccd))


## v0.62.3 (2026-09-03)

### Bug Fixes

- A normal outcome should not look like a failure ([#322](https://github.com/Krande/adapy/pull/322),
  [`62eb64f`](https://github.com/Krande/adapy/commit/62eb64f66e225ac1552888c202ddf732dcbc0384))


## v0.62.2 (2026-09-03)

### Bug Fixes

- Explain the issue-target token per forge ([#321](https://github.com/Krande/adapy/pull/321),
  [`26653c8`](https://github.com/Krande/adapy/commit/26653c891441589cbeba712284421bbc37c01955))


## v0.62.1 (2026-09-03)

### Bug Fixes

- **tests**: Skip the WASM host invariant outside a source checkout
  ([#320](https://github.com/Krande/adapy/pull/320),
  [`c7aa8f3`](https://github.com/Krande/adapy/commit/c7aa8f385855628e9fe03af05599602f25649598))


## v0.62.0 (2026-09-03)

### Features

- **rest**: Preserve a failed job's input in an admin-only failure corpus
  ([#319](https://github.com/Krande/adapy/pull/319),
  [`319c977`](https://github.com/Krande/adapy/commit/319c977acc537aa4dda4bc610895e05b0bb29380))


## v0.61.6 (2026-09-03)

### Bug Fixes

- A lost connection must not leave a process permanently broken
  ([#318](https://github.com/Krande/adapy/pull/318),
  [`06bf6cb`](https://github.com/Krande/adapy/commit/06bf6cb39664511b647818c7f92a4a9d0ef646b8))


## v0.61.5 (2026-09-03)

### Bug Fixes

- **cadit**: Unblock wasm ifc/mesh conversions and unnamed SAT faces
  ([#317](https://github.com/Krande/adapy/pull/317),
  [`7e6be3c`](https://github.com/Krande/adapy/commit/7e6be3c47b76c9ead1d8dcce6d6ec5f780e02b9d))

### Chores

- **deps**: Bump the dependencies group with 2 updates
  ([#297](https://github.com/Krande/adapy/pull/297),
  [`43a1915`](https://github.com/Krande/adapy/commit/43a1915bd0fd99f66b61ec229d820c33d471439e))


## v0.61.4 (2026-09-03)

### Bug Fixes

- **rest**: Actually cancel an in-process plugin job
  ([#309](https://github.com/Krande/adapy/pull/309),
  [`144aa8d`](https://github.com/Krande/adapy/commit/144aa8d8398867608e52585f0ad8c908472f5585))


## v0.61.3 (2026-09-02)

### Bug Fixes

- **frontend**: The Build line drops a release tag, showing only the version
  ([#316](https://github.com/Krande/adapy/pull/316),
  [`2f1091f`](https://github.com/Krande/adapy/commit/2f1091fda2541014c489660d2e79d59f24075c5e))


## v0.61.2 (2026-09-02)

### Bug Fixes

- **ci**: Build macOS natively on arm64 instead of under Rosetta
  ([#315](https://github.com/Krande/adapy/pull/315),
  [`3b71617`](https://github.com/Krande/adapy/commit/3b71617f82ae4f724b6f47cd347bb40b5596d1b7))

### Chores

- **tests**: Assert the T-bar's segments and swept volume
  ([#314](https://github.com/Krande/adapy/pull/314),
  [`599c592`](https://github.com/Krande/adapy/commit/599c5923e9595dcd57c358254df53162d9e65b50))


## v0.61.1 (2026-09-02)

### Bug Fixes

- Two ways a Sesam deck fails the FEA bake outright
  ([#306](https://github.com/Krande/adapy/pull/306),
  [`4ae6e49`](https://github.com/Krande/adapy/commit/4ae6e49bb223e11f282afa03abf909810dfa77e8))


## v0.61.0 (2026-09-02)

### Features

- **api**: Let a plugin job require an admin, from two sources that only tighten
  ([#313](https://github.com/Krande/adapy/pull/313),
  [`79651a5`](https://github.com/Krande/adapy/commit/79651a5cfabd52fe2d903283bc8835b825884e85))


## v0.60.0 (2026-09-02)

### Features

- One Audit tab, fronted by an overview you can click into
  ([#312](https://github.com/Krande/adapy/pull/312),
  [`65ee4ba`](https://github.com/Krande/adapy/commit/65ee4bae1a89f1e2dd7e6ced43fb89cd901adc67))


## v0.59.0 (2026-09-01)

### Features

- An API-side env hook, so a deployment can authenticate its own API
  ([#311](https://github.com/Krande/adapy/pull/311),
  [`c87b106`](https://github.com/Krande/adapy/commit/c87b10611cd6d3ef3edc08be210ba157c880c408))


## v0.58.0 (2026-09-01)

### Features

- **queue**: Let the worker registry live in its own KV bucket
  ([#310](https://github.com/Krande/adapy/pull/310),
  [`891470c`](https://github.com/Krande/adapy/commit/891470c934ddba20e4c33959cbf740c4348f8990))


## v0.57.0 (2026-08-31)

### Features

- **worker**: Let a deployment disable a capability without a rebuild
  ([#302](https://github.com/Krande/adapy/pull/302),
  [`cfa3858`](https://github.com/Krande/adapy/commit/cfa3858ee672e81aff534e3313f3fa34b6f54f53))


## v0.56.0 (2026-08-31)

### Chores

- **worker-trust**: A withheld capability must not look like an absent one
  ([#304](https://github.com/Krande/adapy/pull/304),
  [`8a42c59`](https://github.com/Krande/adapy/commit/8a42c59df366e185b4c4281c137ad5f81e4d1617))

### Features

- **worker**: Advertise a capability only when fit to serve it
  ([#305](https://github.com/Krande/adapy/pull/305),
  [`2bc25cf`](https://github.com/Krande/adapy/commit/2bc25cfa7246b0bdba12d8885a6c7af40f8298e2))


## v0.55.0 (2026-08-31)

### Features

- **external-models**: Providers that read as the signed-in user
  ([#301](https://github.com/Krande/adapy/pull/301),
  [`971f78f`](https://github.com/Krande/adapy/commit/971f78f7e06f5183bc8ad51ff3388a52701d5363))


## v0.54.0 (2026-08-31)

### Features

- **queue**: Make WebSocket and nkey auth actually reachable
  ([#303](https://github.com/Krande/adapy/pull/303),
  [`00ce40c`](https://github.com/Krande/adapy/commit/00ce40c397d0429ec4c9e7c69b445290dc513309))


## v0.53.0 (2026-08-31)

### Features

- **plugins**: Let one plugin address several non-interchangeable pools
  ([#300](https://github.com/Krande/adapy/pull/300),
  [`d516bc7`](https://github.com/Krande/adapy/commit/d516bc7560ef5633a10ae8fe51f4ad333f9694cb))


## v0.52.1 (2026-08-31)

### Bug Fixes

- **worker**: A plugin job must not die because `resource` is POSIX-only
  ([#299](https://github.com/Krande/adapy/pull/299),
  [`3038c55`](https://github.com/Krande/adapy/commit/3038c55c8bb44090490f72dd98b933f6bb20d79b))


## v0.52.0 (2026-08-31)

### Features

- **queue**: Let a worker connect without the right to administer JetStream
  ([#298](https://github.com/Krande/adapy/pull/298),
  [`e6110c9`](https://github.com/Krande/adapy/commit/e6110c9cace6409dfa894f1e83724cc46d47f9e7))


## v0.51.2 (2026-08-30)

### Bug Fixes

- **queue**: Write the audit row before a worker can see the job
  ([#296](https://github.com/Krande/adapy/pull/296),
  [`63c62bc`](https://github.com/Krande/adapy/commit/63c62bca7586b0b97872099b40f508b7034d4988))


## v0.51.1 (2026-08-30)

### Bug Fixes

- **restore-jobs**: End the poll when the server no longer knows the job
  ([#295](https://github.com/Krande/adapy/pull/295),
  [`be9fdaf`](https://github.com/Krande/adapy/commit/be9fdaf93aef6509cd569373458ffb5cb9db2873))


## v0.51.0 (2026-08-30)

### Features

- **external-models**: Upload, declared by the provider and gzipped on the way
  ([#294](https://github.com/Krande/adapy/pull/294),
  [`5a65e07`](https://github.com/Krande/adapy/commit/5a65e07c8e28ecd7a23e78273ab669c6774837ca))


## v0.50.0 (2026-08-30)

### Chores

- Name things by what they do, not by who consumes them
  ([#293](https://github.com/Krande/adapy/pull/293),
  [`e1ab574`](https://github.com/Krande/adapy/commit/e1ab574c37593520cb61368f85fb45e8a9baeb5a))

### Features

- **external-models**: The panel, the binding, and the fixes found running it
  ([#292](https://github.com/Krande/adapy/pull/292),
  [`ee9248e`](https://github.com/Krande/adapy/commit/ee9248e922b1676e96871e8e319340b420248d68))


## v0.49.0 (2026-08-29)

### Features

- UI for the external-model API — scope binding and a model list
  ([#288](https://github.com/Krande/adapy/pull/288),
  [`56aac04`](https://github.com/Krande/adapy/commit/56aac0473489ea63fbb87fb4c388c8e08c4742f4))


## v0.48.0 (2026-08-28)

### Features

- **plugins**: External-model API with a built-in object-store provider
  ([#287](https://github.com/Krande/adapy/pull/287),
  [`daffa10`](https://github.com/Krande/adapy/commit/daffa10c69ba5fc62d50959a5d2fb4b9cde78534))


## v0.47.2 (2026-08-27)

### Bug Fixes

- SIN pointer-table truncation, .SIN deep links, and an additive plugin API (1.1.0)
  ([#286](https://github.com/Krande/adapy/pull/286),
  [`b8e4774`](https://github.com/Krande/adapy/commit/b8e477421b6f516f5bba3532ab719e4bd6edc342))

### Chores

- Ignore claude ([#284](https://github.com/Krande/adapy/pull/284),
  [`a69cff8`](https://github.com/Krande/adapy/commit/a69cff8791396b5beab21f37d307ca5ab9123b31))

- **ci**: Gate the committed viewer bundle on where its strings came from
  ([#285](https://github.com/Krande/adapy/pull/285),
  [`a124d40`](https://github.com/Krande/adapy/commit/a124d4049fb75bb4294d3bf41583300a4486cc2e))


## v0.47.1 (2026-08-27)

### Bug Fixes

- **frontend**: Give dependency pre-bundling the same esnext target as the build
  ([#282](https://github.com/Krande/adapy/pull/282),
  [`a01ecd7`](https://github.com/Krande/adapy/commit/a01ecd752e3e1e3c33236ee4ab98c4729caec0d3))

- **plugins**: Repaint plugin panels when the theme changes
  ([#283](https://github.com/Krande/adapy/pull/283),
  [`75b3bba`](https://github.com/Krande/adapy/commit/75b3bba4efb7b4f0590b86551c3364abe3d72437))

### Chores

- Bump deputy to v0.5.3 and trigger pr-review on labeled
  ([#279](https://github.com/Krande/adapy/pull/279),
  [`256bb3f`](https://github.com/Krande/adapy/commit/256bb3fe45e29372e3b290651038f8dc9f062f13))

- **ci**: Profile PRs without pull_request_target ([#281](https://github.com/Krande/adapy/pull/281),
  [`7ee21d1`](https://github.com/Krande/adapy/commit/7ee21d18fcaccf2cf25969b0168193b042552fde))


## v0.47.0 (2026-08-26)

### Features

- Accept and manage published dataset blobs under assets/
  ([#278](https://github.com/Krande/adapy/pull/278),
  [`68eb3c1`](https://github.com/Krande/adapy/commit/68eb3c1605599e4faba9ca88d4592467f6d35a02))


## v0.46.2 (2026-08-26)

### Bug Fixes

- Resolve a part's absolute placement once, not once per element
  ([#277](https://github.com/Krande/adapy/pull/277),
  [`5f5964d`](https://github.com/Krande/adapy/commit/5f5964d51bbba623212bffef064dcf271da9d926))


## v0.46.1 (2026-08-26)

### Chores

- Document the `ada` CLI and pin it against drift ([#275](https://github.com/Krande/adapy/pull/275),
  [`f10c924`](https://github.com/Krande/adapy/commit/f10c924eac109798e22e7b960cf9c601be2d68ee))


## v0.46.0 (2026-08-26)

### Features

- Put the CAD backends under a parity gate and bridge handles into pythonocc
  ([#274](https://github.com/Krande/adapy/pull/274),
  [`1cd1303`](https://github.com/Krande/adapy/commit/1cd1303843b4ecc0352443b748ef44f3e349e21a))


## v0.45.8 (2026-08-26)

### Bug Fixes

- **viewer**: Stand spec-conformant Y-up glTF upright in the Z-up scene
  ([#276](https://github.com/Krande/adapy/pull/276),
  [`7a557b6`](https://github.com/Krande/adapy/commit/7a557b69d2cbe8e0ceb56ccd5ce8352efa0c10b4))

### Chores

- **ci**: Bump deputy to v0.5.2 and drop the inline gitpython pin
  ([#273](https://github.com/Krande/adapy/pull/273),
  [`7e391bf`](https://github.com/Krande/adapy/commit/7e391bf7cbc52766c6a479d8870a06a0677b8f01))


## v0.45.7 (2026-08-25)

### Bug Fixes

- **occ**: Name OCCT's own alerts when a BOPAlgo run fails
  ([#272](https://github.com/Krande/adapy/pull/272),
  [`3bd743a`](https://github.com/Krande/adapy/commit/3bd743a5c20e1384f9f02765a3c293e0d64e9018))


## v0.45.6 (2026-08-25)

### Bug Fixes

- Selecting a spatial container names it and describes it
  ([#271](https://github.com/Krande/adapy/pull/271),
  [`c573ee4`](https://github.com/Krande/adapy/commit/c573ee49302fdcb42185d1fc5600ae39c812de4c))


## v0.45.5 (2026-08-25)

### Bug Fixes

- Close leaked mkstemp fds and gate tests/comms/rest on pull requests
  ([#270](https://github.com/Krande/adapy/pull/270),
  [`25269fb`](https://github.com/Krande/adapy/commit/25269fb978b14e6621478a44bb0203438790ac38))


## v0.45.4 (2026-08-25)

### Bug Fixes

- Give a procedural compile log its own run identity
  ([#269](https://github.com/Krande/adapy/pull/269),
  [`88ba77a`](https://github.com/Krande/adapy/commit/88ba77a48295ad5bc1b454cb03cd2626dcf636f1))


## v0.45.3 (2026-08-25)

### Bug Fixes

- **rest**: Stop doc normalizers deleting keys they do not declare
  ([#268](https://github.com/Krande/adapy/pull/268),
  [`f1f2624`](https://github.com/Krande/adapy/commit/f1f26243cf5fb09158d7641fd9a001988d31a136))


## v0.45.2 (2026-08-25)

### Bug Fixes

- **rest**: Keep blueprint_name through doc normalization
  ([#267](https://github.com/Krande/adapy/pull/267),
  [`7fcaad8`](https://github.com/Krande/adapy/commit/7fcaad8f70b1427b45545f37d109e45a01c86c6c))


## v0.45.1 (2026-08-25)

### Bug Fixes

- **cad**: Make shape-distance queries work on the default backend
  ([#266](https://github.com/Krande/adapy/pull/266),
  [`3f6564d`](https://github.com/Krande/adapy/commit/3f6564d258c03c83dd2d9f12c06389c772aa42a5))

### Chores

- **frontend**: Clear the open npm security advisories in the lockfile
  ([#265](https://github.com/Krande/adapy/pull/265),
  [`5ceafc4`](https://github.com/Krande/adapy/commit/5ceafc46722261840cb1800f5217938c3100efe7))


## v0.45.0 (2026-08-24)

### Features

- **visit**: Carry stable node identity through the scene hierarchy
  ([#264](https://github.com/Krande/adapy/pull/264),
  [`5305ea0`](https://github.com/Krande/adapy/commit/5305ea002884ba58c09be413b4dab4f2eae5c37c))


## v0.44.1 (2026-08-24)

### Bug Fixes

- **cad**: Guard the native merge_cells against a single operand
  ([#263](https://github.com/Krande/adapy/pull/263),
  [`b3aa5af`](https://github.com/Krande/adapy/commit/b3aa5afce6b13ab0ca46cc97ab4527a5a743d3b0))


## v0.44.0 (2026-08-24)

### Features

- **viewer**: Let a deployment pick the default UI shell at runtime
  ([#262](https://github.com/Krande/adapy/pull/262),
  [`80ea7dc`](https://github.com/Krande/adapy/commit/80ea7dc1e36aaf4e5cabf58184889d31ca4b37ab))


## v0.43.1 (2026-08-24)

### Bug Fixes

- **plugins**: Make the plugin overlay reach the CSS pipeline
  ([#261](https://github.com/Krande/adapy/pull/261),
  [`1749219`](https://github.com/Krande/adapy/commit/174921976c337aebfb86fddb61115a23ed190654))


## v0.43.0 (2026-08-23)

### Features

- **viewer-api**: Add a publicly-readable settings namespace for plugin config
  ([#260](https://github.com/Krande/adapy/pull/260),
  [`b128aa2`](https://github.com/Krande/adapy/commit/b128aa26b37c03ce36cdeccf1ec7a4ae63650416))


## v0.42.1 (2026-08-23)

### Bug Fixes

- **viewer**: Reach is_offerable without importing ada.topo_model
  ([#259](https://github.com/Krande/adapy/pull/259),
  [`b0b01c9`](https://github.com/Krande/adapy/commit/b0b01c96cf5f3352f3d83cfc65032d5e3d6e2fb0))


## v0.42.0 (2026-08-23)

### Features

- **viewer**: Acquire access tokens for other resources in the OIDC client
  ([#258](https://github.com/Krande/adapy/pull/258),
  [`9f2a6e4`](https://github.com/Krande/adapy/commit/9f2a6e4f026d8c9ee2eb857810c5e98618bc4581))


## v0.41.0 (2026-08-22)

### Features

- **engines**: Let a worker advertise a procedural engine it has installed
  ([#257](https://github.com/Krande/adapy/pull/257),
  [`b38babc`](https://github.com/Krande/adapy/commit/b38babc1b03f59c20e3e359c67fd90172e472698))


## v0.40.0 (2026-08-22)

### Features

- UI-shell plugin system and the @/viewer-core contract
  ([#256](https://github.com/Krande/adapy/pull/256),
  [`f6c4529`](https://github.com/Krande/adapy/commit/f6c4529036efe9b3fe75452e759f215160786c8e))


## v0.39.0 (2026-08-22)

### Chores

- Migrate CI to deputy and publish to PyPI directly
  ([#255](https://github.com/Krande/adapy/pull/255),
  [`d8f6912`](https://github.com/Krande/adapy/commit/d8f6912398171f263daa12a0c1cddc20e295b371))

### Features

- **worker**: Consume every advertised capability pool, not just the first
  ([#254](https://github.com/Krande/adapy/pull/254),
  [`4cff3f3`](https://github.com/Krande/adapy/commit/4cff3f37c803c35c9bd13f445eb25bfb6440a13c))


## v0.38.0 (2026-08-22)

### Features

- Add an admin plugin region and a plugin model-load handle
  ([#253](https://github.com/Krande/adapy/pull/253),
  [`d864467`](https://github.com/Krande/adapy/commit/d864467cfc01d3e01ead6cbc33f556305eb51ed7))


## v0.37.0 (2026-08-17)

### Features

- Viewer plugin-system scaffolding (extension-point framework)
  ([#250](https://github.com/Krande/adapy/pull/250),
  [`94c3536`](https://github.com/Krande/adapy/commit/94c353686a710069a85f3e4adfd869d601cdc93c))


## v0.36.0 (2026-08-16)

### Features

- Sesam SIN/SIF reader and writer enrichments ([#251](https://github.com/Krande/adapy/pull/251),
  [`bbee7b4`](https://github.com/Krande/adapy/commit/bbee7b4a552305a8d441448df1f921bdd03182fe))


## v0.35.1 (2026-08-15)

### Bug Fixes

- Pin trimesh 5.x and declare openpyxl as an explicit dependency
  ([#249](https://github.com/Krande/adapy/pull/249),
  [`187dbd7`](https://github.com/Krande/adapy/commit/187dbd79f36639cd77856b913cedb4d1fa8eb13a))


## v0.35.0 (2026-08-14)

### Features

- Procedural cell-modelling engine + viewer cellbuilder
  ([#248](https://github.com/Krande/adapy/pull/248),
  [`4fe5e8a`](https://github.com/Krande/adapy/commit/4fe5e8ab3ab2d00722d432c2ff17fe3a0cfcb5d2))


## v0.34.1 (2026-07-26)

### Bug Fixes

- Weld thick curved-shell cap-wall seams watertight
  ([#246](https://github.com/Krande/adapy/pull/246),
  [`e85a9ca`](https://github.com/Krande/adapy/commit/e85a9ca8444c2cc1c9e7fae2dab99ce76f71a9a8))


## v0.34.0 (2026-07-20)

### Features

- Analytic FEM→CAD export across step/ifc/xml with native-first geometry and produced-file parity
  ([#245](https://github.com/Krande/adapy/pull/245),
  [`37db6ed`](https://github.com/Krande/adapy/commit/37db6edcb0a22cd4452bca36bbba6689ea78d37b))


## v0.33.0 (2026-07-18)

### Features

- Worker detail modal in the admin Workers tab ([#244](https://github.com/Krande/adapy/pull/244),
  [`497c226`](https://github.com/Krande/adapy/commit/497c22691d999456a67c7540d189f192f6fc030f))


## v0.32.1 (2026-07-17)

### Bug Fixes

- Bump adacpp pins to 0.16.1 ([#243](https://github.com/Krande/adapy/pull/243),
  [`dbf05f3`](https://github.com/Krande/adapy/commit/dbf05f385ed68c7c7692f8cf7e0e6826e0552eec))


## v0.32.0 (2026-07-17)

### Chores

- Skip the tess-env source lint when there is no source tree
  ([#241](https://github.com/Krande/adapy/pull/241),
  [`a3d0066`](https://github.com/Krande/adapy/commit/a3d0066b3d160c365210cedf799da957df6c5e74))

### Features

- Neutral B-rep connectivity store for lossless GeniE concept-XML roundtrips
  ([#242](https://github.com/Krande/adapy/pull/242),
  [`8813841`](https://github.com/Krande/adapy/commit/8813841b15819ea6628c5500bf27d490a7e955c7))


## v0.31.0 (2026-07-15)

### Features

- Emit real ACIS SAT in the Genie XML writer so Genie stops rebuilding it on import
  ([#238](https://github.com/Krande/adapy/pull/238),
  [`53b7e63`](https://github.com/Krande/adapy/commit/53b7e63ef3e25cb9e7e608d7b3ea60ed03e169e1))


## v0.30.1 (2026-07-15)

### Bug Fixes

- Drop the empty env block that invalidated publish-image
  ([#240](https://github.com/Krande/adapy/pull/240),
  [`a427771`](https://github.com/Krande/adapy/commit/a427771ea1f516ff5b3a03509adc4b0c47a16b15))


## v0.30.0 (2026-07-15)

### Features

- Discover tessellation tracks from adacpp and publish them to the API
  ([#239](https://github.com/Krande/adapy/pull/239),
  [`90e03a0`](https://github.com/Krande/adapy/commit/90e03a0d11c1fd4b58ce9b925df988031def2904))


## v0.29.0 (2026-07-14)

### Bug Fixes

- **chart**: Heartbeat livenessProbe opt-in — stop crashlooping capability workers
  ([`b606c1d`](https://github.com/Krande/adapy/commit/b606c1d7cbf7175f159eb9f2217d6f6615a8e211))

### Features

- Lazy shape store, native IFC pipeline, in-browser conversion, viewer mesh tools
  ([#235](https://github.com/Krande/adapy/pull/235),
  [`ec25512`](https://github.com/Krande/adapy/commit/ec2551246bf89e17e47270fce56eb23ef384665b))


## v0.28.0 (2026-07-03)

### Features

- Native geometry coverage, FEM-CAD merge, and cross-format parity fixes
  ([#234](https://github.com/Krande/adapy/pull/234),
  [`d488379`](https://github.com/Krande/adapy/commit/d4883799d4e965b81dcdc29abfae049fa8fe0afd))


## v0.27.0 (2026-06-30)

### Features

- Native no-OCC STEP/IFC conversion pipeline wired into the viewer worker
  ([#232](https://github.com/Krande/adapy/pull/232),
  [`3bc633c`](https://github.com/Krande/adapy/commit/3bc633ca8149d1d9fdb172d662d90fff78e8d986))


## v0.26.0 (2026-06-25)

### Features

- OCC-free libtess2 CAD→GLB tessellation pipeline + audit tooling
  ([#230](https://github.com/Krande/adapy/pull/230),
  [`956e8b0`](https://github.com/Krande/adapy/commit/956e8b0a676de9c8e145447ac72b28db2b00290b))


## v0.25.0 (2026-06-20)

### Features

- Streaming conversion + FEA bake, leaner concept objects, audit-panel and curved-plate/SAT fixes
  ([#228](https://github.com/Krande/adapy/pull/228),
  [`a3b50e7`](https://github.com/Krande/adapy/commit/a3b50e70361de42a31bffad960f3bb35eb5153cb))


## v0.24.0 (2026-06-18)

### Features

- Memory-bounded streaming IFC writer for large FEM to IFC
  ([#227](https://github.com/Krande/adapy/pull/227),
  [`124a50e`](https://github.com/Krande/adapy/commit/124a50e132f23d3ad1289a89ef118c616c5cc5e0))


## v0.23.1 (2026-06-18)

### Bug Fixes

- Write swept welds to IFC without p1/p2 ([#226](https://github.com/Krande/adapy/pull/226),
  [`71850c2`](https://github.com/Krande/adapy/commit/71850c283f48edfa15ccaefa951b88712693820f))


## v0.23.0 (2026-06-17)

### Features

- In-browser WASM conversion engine with full worker-matrix parity
  ([#225](https://github.com/Krande/adapy/pull/225),
  [`ef540ff`](https://github.com/Krande/adapy/commit/ef540ff79ab3448434b03f6f030f11f0dcd36bf5))


## v0.22.0 (2026-06-14)

### Features

- Round-trip all Part primitives to/from IFC (#16)
  ([#224](https://github.com/Krande/adapy/pull/224),
  [`112a865`](https://github.com/Krande/adapy/commit/112a86527a9e0b41369abd0e1569f7a2778be47c))


## v0.21.0 (2026-06-14)

### Features

- IFC geometry-primitive coverage (#47) — Tiers 1–3
  ([#223](https://github.com/Krande/adapy/pull/223),
  [`f9990e4`](https://github.com/Krande/adapy/commit/f9990e4264ebe3d8e8c38aa002783e593c43c4d4))


## v0.20.2 (2026-06-14)

### Bug Fixes

- Edge-overlay highlight on high-index objects (highp int) + cross-buffer guard
  ([#222](https://github.com/Krande/adapy/pull/222),
  [`5a547bc`](https://github.com/Krande/adapy/commit/5a547bca2a5ca22bc8e6ca6b5ebe7b709b459058))


## v0.20.1 (2026-06-12)

### Bug Fixes

- Touching is not overlapping in is_face_inside_box
  ([#221](https://github.com/Krande/adapy/pull/221),
  [`7e9f5cf`](https://github.com/Krande/adapy/commit/7e9f5cf7363432c41b4944dd95b87af1574e78eb))


## v0.20.0 (2026-06-11)

### Features

- Storage panel revamp with user file management and viewer UX fixes
  ([#220](https://github.com/Krande/adapy/pull/220),
  [`72d9a3d`](https://github.com/Krande/adapy/commit/72d9a3d231af48846bba12b84b5b7029a7ec4df4))


## v0.19.0 (2026-06-11)

### Features

- Per-worker memory caps and crash-proof job consumption
  ([#219](https://github.com/Krande/adapy/pull/219),
  [`a1839cc`](https://github.com/Krande/adapy/commit/a1839cc1c0c8c78db61ff67414544c414b545fd5))


## v0.18.4 (2026-06-11)

### Bug Fixes

- Arc-sense face rebuilds and id-keyed viewer selection
  ([#218](https://github.com/Krande/adapy/pull/218),
  [`ccab2d8`](https://github.com/Krande/adapy/commit/ccab2d81c6a0aa5cb37b997e77308a3be7949f7c))


## v0.18.3 (2026-06-10)

### Bug Fixes

- Bound runaway faces in streaming STEP tessellation
  ([#217](https://github.com/Krande/adapy/pull/217),
  [`3028d45`](https://github.com/Krande/adapy/commit/3028d45861f8bd566f6e29328b626b01e13c5237))


## v0.18.2 (2026-06-10)

### Bug Fixes

- Derive loft-face normal from wire geometry when face_plane is None
  ([#216](https://github.com/Krande/adapy/pull/216),
  [`beb4339`](https://github.com/Krande/adapy/commit/beb4339c4cb535b1a368f3f34f0ce2e9305c13df))


## v0.18.1 (2026-06-10)

### Bug Fixes

- Bound memory of streaming STEP->GLB conversion ([#214](https://github.com/Krande/adapy/pull/214),
  [`a1684d8`](https://github.com/Krande/adapy/commit/a1684d870c7b18fb2b451561827a7bbd04ff7c8b))


## v0.18.0 (2026-06-09)

### Features

- Apply STEP assembly-instance transforms in the streaming reader
  ([#213](https://github.com/Krande/adapy/pull/213),
  [`7165e64`](https://github.com/Krande/adapy/commit/7165e6442cfbd4ed8c8ab7314cad559ad54e59f0))


## v0.17.3 (2026-06-09)

### Bug Fixes

- Orphaned last-deployed SHA must not brick the detect job
  ([#212](https://github.com/Krande/adapy/pull/212),
  [`d78b30a`](https://github.com/Krande/adapy/commit/d78b30a6c03c007c11a8fb95c8d2768149bca186))


## v0.17.2 (2026-06-09)

### Bug Fixes

- Per-solid tessellation timeout so one hung solid cannot freeze the STEP conversion
  ([#211](https://github.com/Krande/adapy/pull/211),
  [`f7e04da`](https://github.com/Krande/adapy/commit/f7e04da2e4ccda6b61e36f7e9239fbf4ff2e1a88))


## v0.17.1 (2026-06-09)

### Bug Fixes

- Reserve a CPU for the STEP tessellation pool to stop the redelivery cascade
  ([#210](https://github.com/Krande/adapy/pull/210),
  [`df58505`](https://github.com/Krande/adapy/commit/df58505ee4db608c8ac2ddab3b91e52a05c06cd6))


## v0.17.0 (2026-06-09)

### Features

- Kernel-free streaming STEP reader and memory-bounded STEP to GLB conversion
  ([#209](https://github.com/Krande/adapy/pull/209),
  [`1f219f1`](https://github.com/Krande/adapy/commit/1f219f1237699313ec1957a13df491c7b2d7bde1))


## v0.16.0 (2026-06-08)

### Features

- FEM streaming-viewer unification, robust non-destructive multipart merge, and adacpp 0.6.0
  ([#207](https://github.com/Krande/adapy/pull/207),
  [`399a943`](https://github.com/Krande/adapy/commit/399a9432f0742077508e633c6ad6c3ba8f9172d6))


## v0.15.0 (2026-06-06)

### Features

- Array-backed FEM mesh substrate with lazy node/elem proxies
  ([#204](https://github.com/Krande/adapy/pull/204),
  [`7d18cc4`](https://github.com/Krande/adapy/commit/7d18cc42d34fc06d2bd58a90dce21dde3c39a454))


## v0.14.0 (2026-06-06)

### Features

- Fast FEM-shell plate path, FEM->STEP streaming, merged-plate guard
  ([#203](https://github.com/Krande/adapy/pull/203),
  [`e193126`](https://github.com/Krande/adapy/commit/e193126c4d86fd48c06b85c3d1e3b3c278762b97))


## v0.13.0 (2026-06-05)

### Features

- Streaming AP242 STEP writer to avoid FEM-to-STEP worker OOM
  ([#202](https://github.com/Krande/adapy/pull/202),
  [`a8933df`](https://github.com/Krande/adapy/commit/a8933df9818b532f9505931c149deef9c0239601))


## v0.12.0 (2026-06-05)

### Chores

- Drop oversized analysis notebooks from docs, fix gh-pages publish
  ([#200](https://github.com/Krande/adapy/pull/200),
  [`7c98d48`](https://github.com/Krande/adapy/commit/7c98d48adb4d5811e8932d8734524ce8bfa2dbf2))

### Features

- Cross-section + curved-plate + sphere round-trip; valid IFC
  ([#201](https://github.com/Krande/adapy/pull/201),
  [`09efdd6`](https://github.com/Krande/adapy/commit/09efdd64f7a957f854d22334ba3ba8a95ba10b6a))


## v0.11.0 (2026-06-05)

### Features

- FEM→CAD export: O(N) performance, ~2× smaller/faster STEP, fem-to-objects + surface
  reconstruction, viewer/convert fixes ([#199](https://github.com/Krande/adapy/pull/199),
  [`12ec05c`](https://github.com/Krande/adapy/commit/12ec05cb9b9fd2bd5f43f3fde004b241dff04e14))


## v0.10.0 (2026-06-04)

### Chores

- FEA-docs effective-mass comparison tables + publish Pages on docs changes
  ([#195](https://github.com/Krande/adapy/pull/195),
  [`301bf0b`](https://github.com/Krande/adapy/commit/301bf0bf6215c218b5bc19fcee3f445beb13fa82))

### Features

- Fast image builds for viewer/worker/docs ([#197](https://github.com/Krande/adapy/pull/197),
  [`07c51e4`](https://github.com/Krande/adapy/commit/07c51e447e0d3629c4f40efc3d8d7490bdc6f48d))

- Fem mesher fixes and topology graph stable identify feature
  ([#198](https://github.com/Krande/adapy/pull/198),
  [`a964110`](https://github.com/Krande/adapy/commit/a964110c8329700cd8b57c7fe946f416f02bb5d3))


## v0.9.0 (2026-06-03)

### Chores

- Bump the dependencies group across 1 directory with 6 updates
  ([#191](https://github.com/Krande/adapy/pull/191),
  [`f9b5c62`](https://github.com/Krande/adapy/commit/f9b5c62ede529a1fbeaef8fdc34bbf098102b2c4))

- Consume adacpp-published wasm base; drop local OCCT compile + FEA CI
  ([#192](https://github.com/Krande/adapy/pull/192),
  [`da7aebb`](https://github.com/Krande/adapy/commit/da7aebb631fcdd5414c8af646307ed0fe7020eba))

### Features

- FEM 2nd-order element topology, Calculix FRD element-drop fix + effective modal mass
  ([#193](https://github.com/Krande/adapy/pull/193),
  [`3eec771`](https://github.com/Krande/adapy/commit/3eec7711d02a1871798c1f0e0d91f03006c3bd79))


## v0.8.0 (2026-06-03)

### Features

- V0.8 — Backend abstraction, topology, and viewer overhaul
  ([#190](https://github.com/Krande/adapy/pull/190),
  [`2b5cfa3`](https://github.com/Krande/adapy/commit/2b5cfa38b2e1f09f969adb57a86a10340c2be460))


## v0.7.12 (2026-04-15)

### Bug Fixes

- Gxml import issues for some plates with internal edge or point in plate surface
  ([#185](https://github.com/Krande/adapy/pull/185),
  [`5b90a20`](https://github.com/Krande/adapy/commit/5b90a2015743a4e2c8f9774b9d43614a21be0d3b))

- Justification fix, beam offset calc fixes, ifc and glb export fixes and more
  ([#182](https://github.com/Krande/adapy/pull/182),
  [`caaf186`](https://github.com/Krande/adapy/commit/caaf1863a7b4dd71f72f37f3772ff48980628692))

### Chores

- Add profiling scripts, CI workflow, and benchmark configuration
  ([#175](https://github.com/Krande/adapy/pull/175),
  [`30ee010`](https://github.com/Krande/adapy/commit/30ee01042961502025a968873d99697cc8d34aec))

- Bump the dependencies group across 1 directory with 2 updates
  ([#183](https://github.com/Krande/adapy/pull/183),
  [`8e8260f`](https://github.com/Krande/adapy/commit/8e8260f097df8893d60cce961be988ac7a000aed))

- Bump the dependencies group with 5 updates ([#177](https://github.com/Krande/adapy/pull/177),
  [`b3727c8`](https://github.com/Krande/adapy/commit/b3727c8e762c21d93b3154f68365d15a06611cd1))

- Configure git user for commits in GitHub Actions
  ([#176](https://github.com/Krande/adapy/pull/176),
  [`44e4ef3`](https://github.com/Krande/adapy/commit/44e4ef34f7ea12e39f8c3a9711aae5c807520190))


## v0.7.11 (2026-01-28)

### Bug Fixes

- Cog calc ([#174](https://github.com/Krande/adapy/pull/174),
  [`8ef0a67`](https://github.com/Krande/adapy/commit/8ef0a67058d64218a0b161e0e9eb9c3fb6640a89))

### Chores

- Bump actions/upload-artifact from 5 to 6 in the dependencies group
  ([#172](https://github.com/Krande/adapy/pull/172),
  [`9bc4058`](https://github.com/Krande/adapy/commit/9bc40582bcbeb6ccfefbfe8e7f91d762c81d033c))


## v0.7.10 (2025-11-28)

### Bug Fixes

- Websocket implementation ([#171](https://github.com/Krande/adapy/pull/171),
  [`95770e5`](https://github.com/Krande/adapy/commit/95770e5a77bbfd55e38b99f3ddfbedc10c917ef0))

### Chores

- Bump actions/checkout from 5 to 6 in the dependencies group
  ([#170](https://github.com/Krande/adapy/pull/170),
  [`03ca252`](https://github.com/Krande/adapy/commit/03ca25254d9cdf03943f6bfc497b6095d002dfce))


## v0.7.9 (2025-11-20)

### Bug Fixes

- Frontend copy & fixes ([#169](https://github.com/Krande/adapy/pull/169),
  [`a997ff0`](https://github.com/Krande/adapy/commit/a997ff01763085530cd94e0a2ff803cbd43a6b8f))

### Chores

- Bump actions/upload-artifact from 4 to 5 in the dependencies group
  ([#164](https://github.com/Krande/adapy/pull/164),
  [`4274fd6`](https://github.com/Krande/adapy/commit/4274fd62c4f5ecc1c6c0aa40113fba98b41e65f1))

- Bump github/codeql-action from 3 to 4 in the dependencies group
  ([#162](https://github.com/Krande/adapy/pull/162),
  [`50aae8d`](https://github.com/Krande/adapy/commit/50aae8d1a6ae5be9aa63562e7824a26a3317ac27))

- Bump prefix-dev/setup-pixi from 0.9.0 to 0.9.1 in the dependencies group
  ([#161](https://github.com/Krande/adapy/pull/161),
  [`18dbfee`](https://github.com/Krande/adapy/commit/18dbfeeb8f844046454b75de97bd33b2656c24c0))

- Bump prefix-dev/setup-pixi from 0.9.1 to 0.9.2 in the dependencies group
  ([#163](https://github.com/Krande/adapy/pull/163),
  [`be3cdae`](https://github.com/Krande/adapy/commit/be3cdae035c39de4b39069936fda4f26e465a3b4))

- Bump prefix-dev/setup-pixi from 0.9.2 to 0.9.3 in the dependencies group
  ([#165](https://github.com/Krande/adapy/pull/165),
  [`5565e8a`](https://github.com/Krande/adapy/commit/5565e8a26fe47c043ce11dff570875a4547404c0))


## v0.7.8 (2025-09-25)

### Bug Fixes

- Sections refactor and cleanup deprecated websocket handling
  ([#160](https://github.com/Krande/adapy/pull/160),
  [`4c04b6b`](https://github.com/Krande/adapy/commit/4c04b6b523d105bfbbe169bf8d0d6142cdc88445))


## v0.7.7 (2025-09-19)

### Bug Fixes

- Minor sesam io fixes and various bugfixes ([#159](https://github.com/Krande/adapy/pull/159),
  [`9683d99`](https://github.com/Krande/adapy/commit/9683d99f3572c4ea236c6e2f07c8f935fd3f5914))

### Chores

- Bump CodSpeedHQ/action from 3 to 4 in the dependencies group
  ([#157](https://github.com/Krande/adapy/pull/157),
  [`134062b`](https://github.com/Krande/adapy/commit/134062b144295a1e4bb134b3069f50c7f971483c))


## v0.7.6 (2025-09-03)

### Bug Fixes

- Add embed_ada_extension param and conditional handling for ADA…
  ([#156](https://github.com/Krande/adapy/pull/156),
  [`6b07cf6`](https://github.com/Krande/adapy/commit/6b07cf64f54c255c2509f8b2c457fd161a631bef))

### Chores

- Update curve calculations for NumPy 2.0 compatibility and adju…
  ([#155](https://github.com/Krande/adapy/pull/155),
  [`c027383`](https://github.com/Krande/adapy/commit/c0273832245793488df50a3afbb08f7185f8d181))


## v0.7.5 (2025-09-01)

### Bug Fixes

- Sweep profile orientation ([#154](https://github.com/Krande/adapy/pull/154),
  [`91b0e02`](https://github.com/Krande/adapy/commit/91b0e02888773db83ddbd0466e94551dc15d7e08))


## v0.7.4 (2025-08-19)

### Bug Fixes

- Fe points visualization and refactor ([#151](https://github.com/Krande/adapy/pull/151),
  [`30299e4`](https://github.com/Krande/adapy/commit/30299e4c751c202845a405e448d01969510c3f7f))

### Chores

- Bump the dependencies group with 2 updates ([#153](https://github.com/Krande/adapy/pull/153),
  [`e48d0ef`](https://github.com/Krande/adapy/commit/e48d0eff9d04c3bf90835c624d653236889349ea))


## v0.7.3 (2025-08-11)

### Bug Fixes

- Fe group mem ([#150](https://github.com/Krande/adapy/pull/150),
  [`da8175c`](https://github.com/Krande/adapy/commit/da8175c5f12b7662b209c5f58d4a7bf548506212))

### Chores

- Bump prefix-dev/setup-pixi from 0.8.10 to 0.8.11 in the dependencies group
  ([#147](https://github.com/Krande/adapy/pull/147),
  [`e3fe935`](https://github.com/Krande/adapy/commit/e3fe9357cf99d082e9e68dba75eadbd5038c802c))

- Bump prefix-dev/setup-pixi from 0.8.11 to 0.8.12 in the dependencies group
  ([#148](https://github.com/Krande/adapy/pull/148),
  [`7548db6`](https://github.com/Krande/adapy/commit/7548db65d318b64c1f1e7f0e7f042fc4d03d8b9a))

- Bump prefix-dev/setup-pixi from 0.8.12 to 0.8.14 in the dependencies group
  ([#149](https://github.com/Krande/adapy/pull/149),
  [`e827517`](https://github.com/Krande/adapy/commit/e8275179c01b3ae4bb605b3877a3998e0cdde8b4))


## v0.7.2 (2025-07-16)

### Bug Fixes

- Try to use cache on point and direction ([#145](https://github.com/Krande/adapy/pull/145),
  [`b9110dc`](https://github.com/Krande/adapy/commit/b9110dc0febb5f83a1613bf2efe223769c3dcf9e))


## v0.7.1 (2025-06-26)

### Bug Fixes

- Ci-FEM path and update enum ([#143](https://github.com/Krande/adapy/pull/143),
  [`f618684`](https://github.com/Krande/adapy/commit/f618684c9a422e7347d5efca67c0f3805f13dd1f))


## v0.7.0 (2025-06-26)

### Chores

- Bump prefix-dev/setup-pixi from 0.8.8 to 0.8.10 in the dependencies group
  ([#141](https://github.com/Krande/adapy/pull/141),
  [`ea07f86`](https://github.com/Krande/adapy/commit/ea07f860f579cbd67afa22680ded5ff8530a71dc))

### Features

- More primitives, frontend features and more caching
  ([#142](https://github.com/Krande/adapy/pull/142),
  [`04c3066`](https://github.com/Krande/adapy/commit/04c3066338a98c734ff31f6e4142b0e815103fc8))


## v0.6.0 (2025-05-27)

### Chores

- Gxml write features for loads, bc, fix for plates by polygon def
  ([#139](https://github.com/Krande/adapy/pull/139),
  [`ad60cc3`](https://github.com/Krande/adapy/commit/ad60cc3a6b0827fd25ae6a22b7399c4e8b24a976))

### Features

- Optimize viewer selection ([#140](https://github.com/Krande/adapy/pull/140),
  [`2a93166`](https://github.com/Krande/adapy/commit/2a93166681d7c27ef5c14e2aa859ad52d0f2b9f5))


## v0.5.0 (2025-04-30)

### Chores

- Bump prefix-dev/setup-pixi from 0.8.3 to 0.8.5 in the dependencies group
  ([#135](https://github.com/Krande/adapy/pull/135),
  [`3d3d835`](https://github.com/Krande/adapy/commit/3d3d835cbf0bd205a9428bb12954798e999bd147))

### Features

- Add start for urdf loader and drop three-fiber (use threejs directly instead)
  ([#137](https://github.com/Krande/adapy/pull/137),
  [`a9bc5dd`](https://github.com/Krande/adapy/commit/a9bc5dde3539fc909f05aa3b6d79133f45811f33))


## v0.4.4 (2025-04-16)

### Bug Fixes

- Gxml export many groups ([#136](https://github.com/Krande/adapy/pull/136),
  [`98fb68d`](https://github.com/Krande/adapy/commit/98fb68ded593c9710cac79e380821268042223a5))

### Chores

- Fix ci-fem
  ([`a1466a6`](https://github.com/Krande/adapy/commit/a1466a6edeb2d511a51ee4fb42589ba8979eac0a))

- Use pythonpath instead of pypi in pixi deps and, bump pixi gh versions and bump frontend vite
  package
  ([`425c6ec`](https://github.com/Krande/adapy/commit/425c6ec5a8f5157a02182822d48cf1637b3cf79e))


## v0.4.3 (2025-04-07)

### Bug Fixes

- Logging should only affect ada-py namespace ([#133](https://github.com/Krande/adapy/pull/133),
  [`d719a72`](https://github.com/Krande/adapy/commit/d719a72052734656afbc7770354ec1fe2353e521))

### Chores

- Fix nb path in docs link ([#132](https://github.com/Krande/adapy/pull/132),
  [`8d85b59`](https://github.com/Krande/adapy/commit/8d85b5972e4e864d37bab7871b6a4c5f605bcc72))


## v0.4.2 (2025-03-27)

### Bug Fixes

- Update docs and make minor fixes to pipe modelling visualization.
  ([#130](https://github.com/Krande/adapy/pull/130),
  [`5b3c102`](https://github.com/Krande/adapy/commit/5b3c102da40779c86f998dddc900d46ff016f275))


## v0.4.1 (2025-03-14)

### Bug Fixes

- Add renderer option "trimesh" and embed_glb ([#129](https://github.com/Krande/adapy/pull/129),
  [`4eb6dd8`](https://github.com/Krande/adapy/commit/4eb6dd812952c0c97428fddf6ff4c23d05010dfe))

### Chores

- Bump prefix-dev/setup-pixi from 0.8.2 to 0.8.3 in the dependencies group
  ([#128](https://github.com/Krande/adapy/pull/128),
  [`21f96c1`](https://github.com/Krande/adapy/commit/21f96c1fc3dfcc4fbaa72972414e354cb0c6dfd7))


## v0.4.0 (2025-02-17)

### Features

- Partial viewer updates and many small fixes and improvements
  ([#127](https://github.com/Krande/adapy/pull/127),
  [`bb80914`](https://github.com/Krande/adapy/commit/bb809142957172a9ed992c8489f1fbdb9101c0da))


## v0.3.8 (2024-12-20)

### Bug Fixes

- Bug in tapered beam section handling ([#123](https://github.com/Krande/adapy/pull/123),
  [`dd095f7`](https://github.com/Krande/adapy/commit/dd095f70ee9da0adfd52505fbff573bdbfee9ab0))

### Chores

- Update docs ci
  ([`293f7c9`](https://github.com/Krande/adapy/commit/293f7c9cadb2ebbd5f526fc918d7bbe7dc9951e3))


## v0.3.7 (2024-12-15)

### Bug Fixes

- Np complexwarning and string_ ([#122](https://github.com/Krande/adapy/pull/122),
  [`66d5e67`](https://github.com/Krande/adapy/commit/66d5e67eeae7a87d1689e8cc32fe56eac592145a))


## v0.3.6 (2024-12-13)

### Bug Fixes

- Render fem lines and various bugfixes ([#121](https://github.com/Krande/adapy/pull/121),
  [`e18db73`](https://github.com/Krande/adapy/commit/e18db73d78bb70094678d15043a8cf452d3f9b6e))


## v0.3.5 (2024-11-26)

### Bug Fixes

- Bug in ifc rendering with openings and cleanup ([#120](https://github.com/Krande/adapy/pull/120),
  [`1cd0250`](https://github.com/Krande/adapy/commit/1cd025024063dd1245ed1b1db3e5cb803802c8e5))


## v0.3.4 (2024-11-21)

### Bug Fixes

- Minor bugfixes and refactoring ([#119](https://github.com/Krande/adapy/pull/119),
  [`ad22775`](https://github.com/Krande/adapy/commit/ad22775c1842522e0569065abdf6332c4f1cb4c7))


## v0.3.3 (2024-11-10)

### Bug Fixes

- Gxml plate support, mesh-partitioning and viewer improvements
  ([#118](https://github.com/Krande/adapy/pull/118),
  [`88e57cc`](https://github.com/Krande/adapy/commit/88e57ccd7ee6d68518b32c16fb4203105f0bb0f7))

### Chores

- Bump mamba-org/setup-micromamba from 1 to 2 in the dependencies group
  ([#117](https://github.com/Krande/adapy/pull/117),
  [`8d846e8`](https://github.com/Krande/adapy/commit/8d846e8cb15678812e314fb6a827695a95c023f3))


## v0.3.2 (2024-10-10)

### Bug Fixes

- Procedural workflow ([#115](https://github.com/Krande/adapy/pull/115),
  [`6368d4e`](https://github.com/Krande/adapy/commit/6368d4ef1c316d250b85e5337f03429a2de988b3))


## v0.3.1 (2024-09-27)

### Bug Fixes

- Update ci's using micromamba v2 and relies on caching
  ([#114](https://github.com/Krande/adapy/pull/114),
  [`b156d53`](https://github.com/Krande/adapy/commit/b156d53a5c953fddc4616747bb35a66885c5866c))


## v0.3.0 (2024-09-27)

### Features

- Update websocket handling, frontend updates, more bspline support
  ([#113](https://github.com/Krande/adapy/pull/113),
  [`1b15c70`](https://github.com/Krande/adapy/commit/1b15c70f574e8bb01498813cf9e0346bc4ac23ca))


## v0.2.18 (2024-09-04)

### Bug Fixes

- Config rework ([#111](https://github.com/Krande/adapy/pull/111),
  [`62980ac`](https://github.com/Krande/adapy/commit/62980ac06d66dd4ac0545981467dbc6ce022897a))

### Chores

- Bump the dependencies group with 9 updates ([#110](https://github.com/Krande/adapy/pull/110),
  [`f5ad492`](https://github.com/Krande/adapy/commit/f5ad49279ef10152524d42401e343c9c8bb4b077))


## v0.2.17 (2024-09-03)

### Bug Fixes

- Ifc rel mat efficiency ([#109](https://github.com/Krande/adapy/pull/109),
  [`3231486`](https://github.com/Krande/adapy/commit/32314869a695456c59231da6aca960e5d85cc2c8))

### Chores

- Add ci profiling ([#108](https://github.com/Krande/adapy/pull/108),
  [`6f6dca4`](https://github.com/Krande/adapy/commit/6f6dca4215585e43be30f073a85eccc06e564f90))

- Add pipe ifc writing performance profile test
  ([`3dbac82`](https://github.com/Krande/adapy/commit/3dbac8296d77b4f1d202ad5c4869847a1a74f9ec))

- Increase number of objects for ifc write to 500
  ([`fa7665e`](https://github.com/Krande/adapy/commit/fa7665e4cb76876fbe6492f897e9e633d315693e))

- Reduce number of pipes in profiling tests
  ([`91b7ec9`](https://github.com/Krande/adapy/commit/91b7ec9a76dacb4ee04c2627af42d4f1604bcddf))

- Update tests
  ([`347ee56`](https://github.com/Krande/adapy/commit/347ee56d2d2d8e032bd55bb07447f78e9b349abe))


## v0.2.16 (2024-08-12)

### Bug Fixes

- Viewer liveness probe ([#107](https://github.com/Krande/adapy/pull/107),
  [`f398eb5`](https://github.com/Krande/adapy/commit/f398eb50902008d7d93f2944d77972aa7c4962a2))

### Chores

- Fixed mistake in quad element conditional in fem verifier. And added …
  ([#106](https://github.com/Krande/adapy/pull/106),
  [`2a72f2a`](https://github.com/Krande/adapy/commit/2a72f2aff9207a04df859d7e8f86dcc662bd15eb))

- Small update to pixi.lock and pyproject.toml
  ([`33e5972`](https://github.com/Krande/adapy/commit/33e5972fc74b97323becd75430d91433798a1dfd))


## v0.2.15 (2024-08-10)

### Bug Fixes

- Fem tester update ([#105](https://github.com/Krande/adapy/pull/105),
  [`714afc0`](https://github.com/Krande/adapy/commit/714afc0eda96b286ea42126fcca04fc99c0f9523))


## v0.2.14 (2024-08-05)

### Bug Fixes

- Make minor updates to add compatibility with ifcopenshell v0.8
  ([#103](https://github.com/Krande/adapy/pull/103),
  [`829c638`](https://github.com/Krande/adapy/commit/829c6380f8166cc9872969d307ac11ec03b90fa2))

### Chores

- Remove issue templates
  ([`fa146c9`](https://github.com/Krande/adapy/commit/fa146c982e2eaee0647d871819e1acece5d828be))


## v0.2.13 (2024-06-26)

### Bug Fixes

- Bug in sesam fem reader that did not import larger sets
  ([#100](https://github.com/Krande/adapy/pull/100),
  [`6e4af9a`](https://github.com/Krande/adapy/commit/6e4af9a75db9d10192e34122b456eeabcbe60197))

### Chores

- Allow manual dispatch of release
  ([`2eb966b`](https://github.com/Krande/adapy/commit/2eb966bce632881028745f969e85ac939ce1b986))


## v0.2.12 (2024-03-11)

### Bug Fixes

- Pygfx axes helper ([#99](https://github.com/Krande/adapy/pull/99),
  [`3aed586`](https://github.com/Krande/adapy/commit/3aed586299045df9726cde720660de37a8864019))

### Chores

- Use develop branch of ci tool
  ([`233c75d`](https://github.com/Krande/adapy/commit/233c75d13269e9a881a28b0f904618824a1f90d6))


## v0.2.11 (2024-02-23)

### Bug Fixes

- Improve sesam xml writer ([#96](https://github.com/Krande/adapy/pull/96),
  [`f16df5e`](https://github.com/Krande/adapy/commit/f16df5e96bc4b49e535f32a972e84b0c07ac7790))

### Chores

- Use pull_request_target when making tag on PR merge
  ([`5c796e1`](https://github.com/Krande/adapy/commit/5c796e1c6ff6dfa02ed438d8b8d58a7f816ec149))


## v0.2.10 (2024-02-22)

### Bug Fixes

- Concept masses ([#95](https://github.com/Krande/adapy/pull/95),
  [`d07c9c8`](https://github.com/Krande/adapy/commit/d07c9c80670a3472ff5217a75612ce22af5d31e1))


## v0.2.9 (2024-02-21)

### Bug Fixes

- Bugfixes and minor updates ([#94](https://github.com/Krande/adapy/pull/94),
  [`de5ffd4`](https://github.com/Krande/adapy/commit/de5ffd48258f7d46bcfb95c496174f2220296f28))


## v0.2.8 (2024-02-18)

### Bug Fixes

- Updated fem plugin arch ([#92](https://github.com/Krande/adapy/pull/92),
  [`fb05a55`](https://github.com/Krande/adapy/commit/fb05a55fc3296755047962663166a314ad6cf46a))


## v0.2.7 (2024-02-17)

### Bug Fixes

- Viewer conda cli entrypoint ([#91](https://github.com/Krande/adapy/pull/91),
  [`289554c`](https://github.com/Krande/adapy/commit/289554c3ddcc945bf37037eea9650c2f5b066b37))


## v0.2.6 (2024-02-16)

### Bug Fixes

- Code aster updates and abaqus reader/writer fixes ([#90](https://github.com/Krande/adapy/pull/90),
  [`368fad4`](https://github.com/Krande/adapy/commit/368fad4961b3e24f35506294fb8553ac26d7ae44))


## v0.2.5 (2024-02-05)

### Bug Fixes

- Minor bugfix release ([#89](https://github.com/Krande/adapy/pull/89),
  [`46f5b0d`](https://github.com/Krande/adapy/commit/46f5b0daf9c37149951be99672bc6de73e610f85))


## v0.2.4 (2024-01-31)

### Bug Fixes

- Added selection coloring and an info box for the selected object
  ([#88](https://github.com/Krande/adapy/pull/88),
  [`7869156`](https://github.com/Krande/adapy/commit/7869156f3cd4f748d73b7c469314f71a30e030f7))

### Chores

- Fix ci pr review trigger event
  ([`6e3c7d9`](https://github.com/Krande/adapy/commit/6e3c7d93c4bd67a078a7fc84ffb6d3390e31f73a))


## v0.2.3 (2024-01-31)

### Bug Fixes

- Rendering packaging ([#87](https://github.com/Krande/adapy/pull/87),
  [`0be1c28`](https://github.com/Krande/adapy/commit/0be1c28d3a8d2946b4c88ccd1f96276493f3e144))


## v0.2.2 (2024-01-30)

### Bug Fixes

- React misuse and resulting camera bug ([#86](https://github.com/Krande/adapy/pull/86),
  [`017148a`](https://github.com/Krande/adapy/commit/017148a479b7620e3f84e42e8e52d9a32bfeea26))


## v0.2.1 (2024-01-30)

### Bug Fixes

- Stability improvements to websocket handling ([#83](https://github.com/Krande/adapy/pull/83),
  [`e1b39e7`](https://github.com/Krande/adapy/commit/e1b39e7a1e5a95de653686353be3c51f0e55de7b))


## v0.2.0 (2024-01-29)

### Features

- Updated webgl renderer ([#82](https://github.com/Krande/adapy/pull/82),
  [`2f4629e`](https://github.com/Krande/adapy/commit/2f4629e89670f0e50b859296b3bbe32f9edc2a79))


## v0.1.0 (2023-12-21)

### Features

- More rendering options and improved rendering pipeline
  ([#81](https://github.com/Krande/adapy/pull/81),
  [`0fdde8c`](https://github.com/Krande/adapy/commit/0fdde8c7ba7672fb08ef4f4649105ae384c6724b))


## v0.0.44 (2023-12-13)

### Bug Fixes

- Use a simplified variant of the workflows ([#80](https://github.com/Krande/adapy/pull/80),
  [`85f034b`](https://github.com/Krande/adapy/commit/85f034b32fa5812b2a2dd98771ae4a591260222e))

### Chores

- Add semantic release configs ([#79](https://github.com/Krande/adapy/pull/79),
  [`957351d`](https://github.com/Krande/adapy/commit/957351dbbc4573626fb0aae893a2c822f3a1a75c))


## v0.0.34 (2023-03-04)

### Bug Fixes

- Genie xml containing sat data not in zipped blob causing failure
  ([`110e39c`](https://github.com/Krande/adapy/commit/110e39c11c55df5fae5dac179b34a6944ccf6c87))

- Update base image for fem testing
  ([`bdf8373`](https://github.com/Krande/adapy/commit/bdf8373739f46819313a2ee7037428c9aca4ced3))

### Features

- Add basic support for calculating centre of gravity from a Part object
  ([`f0e0527`](https://github.com/Krande/adapy/commit/f0e0527ad75fec0f1efc309a80aa38f69f08c4bb))

- Started adding support for bspline surface in bsplinesurface.py
  ([`a2ee34f`](https://github.com/Krande/adapy/commit/a2ee34f3d001343640e44100b48a0b185a0c3294))


## v0.0.32 (2023-02-22)

### Chores

- Fix formatting
  ([`c8f8038`](https://github.com/Krande/adapy/commit/c8f803864a1a1d160cdaff0d9268622e5145fa4e))
