import ada


def test_plate1_w_hole(tmp_path, plate1):
    plate1.add_boolean(ada.PrimCyl("MyPen", (0.5, 0.5, -0.2), (0.5, 0.5, 0.2), 0.2))
    plate1.to_stp(tmp_path / "MyPlateWithHole.stp")
