"""Writes small STEP files statement by statement, for structures that adapy's own writers do not make."""

_CORNERS = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)]
#: corners of each side of a box, counter-clockwise from outside, and the normal
_SIDES = [
    ((0, 3, 2, 1), (0, 0, -1)),
    ((4, 5, 6, 7), (0, 0, 1)),
    ((0, 1, 5, 4), (0, -1, 0)),
    ((1, 2, 6, 5), (1, 0, 0)),
    ((2, 3, 7, 6), (0, 1, 0)),
    ((3, 0, 4, 7), (-1, 0, 0)),
]


class StepByHand:
    def __init__(self):
        self.lines = []
        app = self.add("APPLICATION_CONTEXT('made by hand')")
        self.product_context = self.add(f"PRODUCT_CONTEXT('',{app},'mechanical')")
        self.definition_context = self.add(f"PRODUCT_DEFINITION_CONTEXT('part definition',{app},'design')")

    def add(self, text):
        self.lines.append(text)
        return f"#{len(self.lines)}"

    # units
    def context(self):
        """A context in metres."""
        unit = self.add("(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT($,.METRE.))")
        angle = self.add("(NAMED_UNIT(*)PLANE_ANGLE_UNIT()SI_UNIT($,.RADIAN.))")
        solid = self.add("(NAMED_UNIT(*)SI_UNIT($,.STERADIAN.)SOLID_ANGLE_UNIT())")
        fine = self.add(f"UNCERTAINTY_MEASURE_WITH_UNIT(LENGTH_MEASURE(1.E-06),{unit},'distance_accuracy_value','')")
        return self.add(
            f"(GEOMETRIC_REPRESENTATION_CONTEXT(3)GLOBAL_UNCERTAINTY_ASSIGNED_CONTEXT(({fine}))"
            f"GLOBAL_UNIT_ASSIGNED_CONTEXT(({unit},{angle},{solid}))REPRESENTATION_CONTEXT('',''))"
        )

    # geometry
    def point(self, *p):
        return self.add("CARTESIAN_POINT('',(%s))" % ",".join(repr(float(x)) for x in p))

    def direction(self, *p):
        return self.add("DIRECTION('',(%s))" % ",".join(repr(float(x)) for x in p))

    def frame(self, at=(0, 0, 0), z=(0, 0, 1), x=(1, 0, 0)):
        return self.add(f"AXIS2_PLACEMENT_3D('',{self.point(*at)},{self.direction(*z)},{self.direction(*x)})")

    def box_faces(self, at=(0, 0, 0), size=(1, 1, 1)):
        p = [tuple(a + c * s for a, c, s in zip(at, corner, size)) for corner in _CORNERS]
        vertex = [self.add(f"VERTEX_POINT('',{self.point(*q)})") for q in p]
        edges, faces = {}, []
        for ring, normal in _SIDES:
            loop = []
            for a, b in zip(ring, ring[1:] + ring[:1]):
                if (b, a) not in edges and (a, b) not in edges:
                    along = self.direction(*[(q > r) - (q < r) for q, r in zip(p[b], p[a])])
                    line = self.add(f"LINE('',{self.point(*p[a])},{self.add(f'VECTOR({chr(39) * 2},{along},1.)')})")
                    edges[a, b] = self.add(f"EDGE_CURVE('',{vertex[a]},{vertex[b]},{line},.T.)")
                edge, same = (edges[a, b], "T") if (a, b) in edges else (edges[b, a], "F")
                loop.append(self.add(f"ORIENTED_EDGE('',*,*,{edge},.{same}.)"))
            bound = self.add(f"FACE_OUTER_BOUND('',{self.add(f'EDGE_LOOP({chr(39) * 2},({chr(44).join(loop)}))')},.T.)")
            x = (1, 0, 0) if not normal[0] else (0, 1, 0)
            plane = self.add(f"PLANE('',{self.frame(p[ring[0]], normal, x)})")
            faces.append(self.add(f"ADVANCED_FACE('',({bound}),{plane},.T.)"))
        return faces

    def solid(self, faces):
        shell = self.add(f"CLOSED_SHELL('',({','.join(faces)}))")
        return self.add(f"MANIFOLD_SOLID_BREP('',{shell})")

    def colour(self, item, rgb):
        c = self.add("COLOUR_RGB('',%s)" % ",".join(repr(float(x)) for x in rgb))
        fill = self.add(f"FILL_AREA_STYLE('',({self.add(f'FILL_AREA_STYLE_COLOUR({chr(39) * 2},{c})')}))")
        side = self.add(f"SURFACE_SIDE_STYLE('',({self.add(f'SURFACE_STYLE_FILL_AREA({fill})')}))")
        style = self.add(f"PRESENTATION_STYLE_ASSIGNMENT(({self.add(f'SURFACE_STYLE_USAGE(.BOTH.,{side})')}))")
        return self.add(f"STYLED_ITEM('',({style}),{item})")

    # structure
    def product(self, name):
        product = self.add(f"PRODUCT('{name}','{name}','',({self.product_context}))")
        formation = self.add(f"PRODUCT_DEFINITION_FORMATION('','',{product})")
        definition = self.add(f"PRODUCT_DEFINITION('design','',{formation},{self.definition_context})")
        return definition, self.add(f"PRODUCT_DEFINITION_SHAPE('','',{definition})")

    def shape(self, items, context, kind="SHAPE_REPRESENTATION"):
        return self.add(f"{kind}('',({','.join(items)}),{context})")

    def part(self, name, items, context, kind="ADVANCED_BREP_SHAPE_REPRESENTATION"):
        """A product with ``items`` in its shape. Returns its definition and representation."""
        definition, its_shape = self.product(name)
        rep = self.shape([self.frame(), *items], context, kind)
        self.add(f"SHAPE_DEFINITION_REPRESENTATION({its_shape},{rep})")
        return definition, rep

    def place(self, parent, child, at=(0, 0, 0), z=(0, 0, 1), x=(1, 0, 0)):
        """``child`` in ``parent``; ``at`` in the unit of the parent."""
        use = self.add(f"NEXT_ASSEMBLY_USAGE_OCCURRENCE('','','',{parent[0]},{child[0]},$)")
        its_shape = self.add(f"PRODUCT_DEFINITION_SHAPE('','',{use})")
        move = self.add(f"ITEM_DEFINED_TRANSFORMATION('','',{self.frame()},{self.frame(at, z, x)})")
        relation = self.add(
            f"(REPRESENTATION_RELATIONSHIP('','',{child[1]},{parent[1]})"
            f"REPRESENTATION_RELATIONSHIP_WITH_TRANSFORMATION({move})SHAPE_REPRESENTATION_RELATIONSHIP())"
        )
        self.add(f"CONTEXT_DEPENDENT_SHAPE_REPRESENTATION({relation},{its_shape})")

    def text(self):
        return (
            "ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION((''),'2;1');\nFILE_NAME('','',(''),(''),'','','');\n"
            "FILE_SCHEMA(('AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }'));\nENDSEC;\nDATA;\n"
            + "".join(f"#{n}={line};\n" for n, line in enumerate(self.lines, 1))
            + "ENDSEC;\nEND-ISO-10303-21;\n"
        )

    def write(self, path):
        path.write_text(self.text())
        return path
