from ada import Assembly


def test_read_c3d20(example_files):
    a = Assembly()
    a.read_fem(example_files / "fem_files/calculix/contact2e.inp")
    beams = list(a.parts.values())[0]
    vol = beams.fem.nodes.vol_cog()
    assert vol == (0.49999999627471, 1.2499999925494, 3.9999999701977)
