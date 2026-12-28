import json
import pathlib
import re

import ifcopenshell

from ada.config import logger


class IfcSqlModel:
    def __init__(self, filepath):
        if isinstance(filepath, str):
            filepath = pathlib.Path(filepath)

        import sqlite3

        self.wrapped_data = None
        self.history_size = 64
        self.history = []
        self.future = []
        self.transaction = None

        self.filepath = filepath
        self.db = sqlite3.connect(self.filepath)
        self.db.row_factory = sqlite3.Row

        self.cursor = self.db.cursor()

        try:
            self.cursor.execute("SELECT preprocessor, schema, mvd FROM metadata LIMIT 1")
            row = self.cursor.fetchone()
            if row[0] != "IfcOpenShell-1.0.0":
                assert False, "SQLite schema not supported."
        except sqlite3.OperationalError:
            assert False, "SQLite schema not supported."

        schema = row[1]
        if schema == "IFC4X3":
            schema = "IFC4X3_add2"
        self.ifc_schema_str = schema
        self.ifc_schema = ifcopenshell.ifcopenshell_wrapper.schema_by_name(schema)
        # Holds one detached instance per IFC class for sqlite_entity to answer schema
        # questions with. ifcopenshell 0.9 dropped new_IfcBaseClass(schema, cls) for a
        # file-bound signature, so create them through an ordinary (empty) file instead.
        self.shadow_file = ifcopenshell.file(schema=schema)
        self.shadow_instances = {}

        self.cursor.execute("SELECT ifc_id, ifc_class FROM id_map")
        self.id_map = {}
        self.class_map = {}
        self.entity_cache = {}
        for row in self.cursor.fetchall():
            self.id_map[row[0]] = row[1]
            self.class_map.setdefault(row[1], []).append(row[0])

        self.preprocess_schema()

    def preprocess_schema(self):
        import ifcopenshell.util.schema

        self.ifc_class_subtypes = {}
        self.ifc_class_attributes = {}
        self.ifc_class_inverse_attributes = {}
        self.ifc_class_references = {}
        self.ifc_class_inverses = {}

        for declaration in self.ifc_schema.entities():
            # print('Dealing with declaration', declaration.name())

            self.ifc_class_subtypes[declaration.name()] = ifcopenshell.util.schema.get_subtypes(declaration)
            self.ifc_class_attributes[declaration.name()] = {a.name(): a for a in declaration.all_attributes()}
            self.ifc_class_inverse_attributes[declaration.name()] = {
                a.name(): a for a in declaration.all_inverse_attributes()
            }

            entity = []
            entity_list = []
            for attribute in declaration.all_attributes():
                primitive = ifcopenshell.util.attribute.get_primitive_type(attribute)
                if primitive == "entity":
                    entity.append(attribute.name())

                    attribute_entity = attribute.type_of_attribute().declared_type()
                    for subtype in ifcopenshell.util.schema.get_subtypes(attribute_entity):
                        self.ifc_class_inverses.setdefault(subtype.name(), {})
                        self.ifc_class_inverses[subtype.name()].setdefault(declaration.name(), [])
                        self.ifc_class_inverses[subtype.name()][declaration.name()].append(attribute.name())

                elif self.is_entity_list(attribute):
                    # print('is an entity list', attribute.name())
                    entity_list.append(attribute.name())

                    for entity_name in re.findall("<entity (.*?)>", str(attribute)):
                        attribute_entity = self.ifc_schema.declaration_by_name(entity_name)
                        for subtype in ifcopenshell.util.schema.get_subtypes(attribute_entity):
                            # self.ifc_class_inverses.setdefault(subtype.name(), set()).add(declaration.name())
                            self.ifc_class_inverses.setdefault(subtype.name(), {})
                            self.ifc_class_inverses[subtype.name()].setdefault(declaration.name(), [])
                            self.ifc_class_inverses[subtype.name()][declaration.name()].append(attribute.name())

            self.ifc_class_references[declaration.name()] = {"entity": entity, "entity_list": entity_list}

    def shadow_instance(self, ifc_class: str):
        """The C++ instance for ``ifc_class`` (``get_attribute_category`` lives there): on
        ifcopenshell 0.8 behind the Python wrapper's ``wrapped_data``, on 0.9 the instance itself."""
        inst = self.shadow_instances.get(ifc_class)
        if inst is None:
            inst = self.shadow_file.create_entity(ifc_class)
            inst = self.shadow_instances[ifc_class] = getattr(inst, "wrapped_data", inst)
        return inst

    def clear_cache(self):
        self.entity_cache = {}

    def create_entity(self, type, *args, **kawrgs):
        assert False

    def by_id(self, ifc_id):
        entity = self.entity_cache.get(ifc_id, None)
        if entity:
            return entity
        ifc_class = self.id_map.get(ifc_id, None)
        if ifc_class:
            entity = sqlite_entity(ifc_id, ifc_class, self)
            self.entity_cache[ifc_id] = entity
            return entity
        self.cursor.execute("SELECT ifc_id, ifc_class FROM id_map LIMIT 1")
        row = self.cursor.fetchone()
        if row:
            self.id_map[row[0]] = row[1]
            entity = sqlite_entity(ifc_id, ifc_class, self)
            self.entity_cache[ifc_id] = entity
            return entity

    def by_guid(self, guid: str) -> dict:
        self.cursor.execute("SELECT ifc_id FROM guid_map WHERE ifc_guid = ? LIMIT 1", (guid,))
        row = self.cursor.fetchone()
        if not row:
            return None

        ifc_id = row[0]
        entity = self.entity_cache.get(ifc_id, None)
        if entity:
            return entity
        entity = self.traverse_raw_sqlite(ifc_id)

        self.entity_cache[ifc_id] = entity

        return entity

    def by_type(self, type, include_subtypes=True):
        # TODO use cached subtypes
        import ifcopenshell.util.schema

        if self.class_map:
            results = []
            subtypes = self.ifc_class_subtypes[type] if include_subtypes else self.ifc_class_subtypes[type][0:1]
            for subtype in subtypes:
                results.extend([self.by_id(i) for i in self.class_map.get(subtype.name(), [])])
            return results
        if include_subtypes:
            declaration = self.ifc_schema.declaration_by_name(type)
            subtypes = [st.name() for st in ifcopenshell.util.schema.get_subtypes(declaration)]
            placeholders = ",".join("?" * len(subtypes))
            self.cursor.execute(f"SELECT ifc_id, ifc_class FROM id_map WHERE ifc_class IN ({placeholders})", subtypes)
            rows = self.cursor.fetchall()
            return [self.by_id(r[0]) for r in rows]
        self.cursor.execute("SELECT ifc_id FROM id_map WHERE ifc_class = ?", (type,))
        rows = self.cursor.fetchall()
        return [self.by_id(r[0]) for r in rows]

    def traverse_raw_sqlite(self, ifc_id, max_levels=None, breadth_first=False) -> dict:
        results = [ifc_id]
        class_map = {}
        result_map = {}
        queue = [ifc_id]
        root_class = self.id_map[ifc_id]
        rel_map = dict()
        while queue:
            if max_levels is not None:
                max_levels -= 1

            cur = queue.pop()
            cur_class = self.id_map[cur]
            class_map[cur] = cur_class
            reference_attributes = self.ifc_class_references[cur_class]
            att_values = set(self.ifc_class_attributes[cur_class].keys())
            attributes = set(reference_attributes["entity"] + reference_attributes["entity_list"])
            value_atts = att_values - attributes
            if cur not in rel_map:
                rel_map[cur_class] = attributes

            if not attributes:
                continue
            att_res = {}
            for attribute in attributes:
                query = f"SELECT {attribute} FROM {self.id_map[cur]} WHERE `ifc_id` = {cur} LIMIT 1"
                self.cursor.execute(query)
                row = self.cursor.fetchone()
                result = row[0]
                if not result:
                    continue
                if isinstance(result, (tuple, list)):
                    results.extend(result)
                    if max_levels is None or max_levels:
                        queue.extend(result)
                elif isinstance(result, str) and "[" in result:
                    result = json.loads(result)
                    results.extend(result)
                    if max_levels is None or max_levels:
                        if isinstance(result[0], (list, tuple)):
                            for r in result:
                                queue.extend(r)
                        else:
                            queue.extend(result)

                else:
                    results.append(result)
                    if max_levels is None or max_levels:
                        queue.append(result)
                att_res[attribute] = result

            for vatt in value_atts:
                query = f"SELECT {vatt} FROM {self.id_map[cur]} WHERE `ifc_id` = {cur} LIMIT 1"
                self.cursor.execute(query)
                row = self.cursor.fetchone()
                result = row[0]
                att_res[vatt] = result

            result_map[cur] = att_res
        # combine results and result_map to create a nested dict of all instances
        # print('traverse results', results)
        key0 = list(result_map.keys())[0]
        result_dict = {root_class: result_map[key0]}
        substitute_int_with_object_from_map(result_dict, result_map)

        return result_dict

    def traverse(self, inst, max_levels=None, breadth_first=False):
        results = [inst]
        queue = [inst]
        while queue:
            if max_levels is not None:
                max_levels -= 1

            cur = queue.pop()
            reference_attributes = self.ifc_class_references[cur.sqlite_wrapper.ifc_class]
            attributes = reference_attributes["entity"] + reference_attributes["entity_list"]
            if not attributes:
                continue

            for attribute in attributes:
                result = getattr(cur, attribute, [])
                if not result:
                    continue
                elif isinstance(result, tuple):
                    results.extend(result)
                    if max_levels is None or max_levels:
                        queue.extend(result)
                else:
                    results.append(result)
                    if max_levels is None or max_levels:
                        queue.append(result)
        # print('traverse results', results)
        return results

    def get_inverse(self, inst, allow_duplicate=False, with_attribute_indices=False):
        query = (
            f"SELECT inverses FROM {inst.sqlite_wrapper.ifc_class} WHERE `ifc_id` = {inst.sqlite_wrapper.id} LIMIT 1"
        )
        self.cursor.execute(query)
        row = self.cursor.fetchone()
        if not row or not row[0]:
            return set()
        return {self.by_id(e) for e in json.loads(row[0])}

    def is_entity_list(self, attribute):
        attribute = str(attribute.type_of_attribute())
        if (attribute.startswith("<list") or attribute.startswith("<set")) and "<entity" in attribute:
            for data_type in re.findall("<(.*?) .*?>", attribute):
                if data_type not in ("list", "set", "select", "entity"):
                    return False
            return True
        return False

    def get_geometry(self, ids: list[int]) -> dict[str, dict]:
        import numpy as np

        ids_csv = ",".join(map(str, ids))
        query = f"SELECT ifc_id, x, y, z, matrix, geometry, verts, edges, faces, material_ids, materials FROM shape LEFT JOIN geometry ON shape.geometry = geometry.id WHERE `ifc_id` IN ({ids_csv})"
        self.cursor.execute(query)
        rows = self.cursor.fetchall()
        shapes = {}
        geometry = {}
        for row in rows:
            if row["geometry"] and row["geometry"] not in geometry:
                geometry[row["geometry"]] = {
                    "verts": np.frombuffer(row["verts"]).tolist() if row["verts"] else [],
                    "edges": np.frombuffer(row["edges"], dtype=np.int64).tolist() if row["edges"] else [],
                    "faces": np.frombuffer(row["faces"], dtype=np.int64).tolist() if row["faces"] else [],
                    "material_ids": (
                        np.frombuffer(row["material_ids"], dtype=np.int64).tolist() if row["material_ids"] else []
                    ),
                    "materials": json.loads(row["materials"]) if row["materials"] else [],
                }
            shapes[row["ifc_id"]] = {
                "co": [row["x"], row["y"], row["z"]],
                "matrix": np.copy(np.frombuffer(row["matrix"]).reshape((4, 4))),
                "geometry": row["geometry"],
            }
        ids_without_geometry = set(ids) - set(shapes.keys())
        for id in ids_without_geometry:
            shapes[id] = {
                "co": [0.0, 0.0, 0.0],
                "matrix": np.eye(4),
                "geometry": None,
            }
        return {"shapes": shapes, "geometry": geometry}


# A plain class, not an ``ifcopenshell.entity_instance`` subclass: from ifcopenshell 0.9 that
# is the SWIG proxy itself and can't carry the ``wrapped_data`` indirection. ``wrapped_data``
# is a shadow instance of the right type, so it answers schema questions (``is_a``, attribute
# categories) on both 0.8 and 0.9 -- the same shape upstream's 0.9 ``sqlite_entity`` took.
class sqlite_entity:
    def __init__(self, ifc_id, ifc_class, sqlite_store: IfcSqlModel = None):
        if not ifc_class:
            logger.debug("%s %s %s", id, ifc_class, sqlite_store)
            assert False
        e = sqlite_store.shadow_instance(ifc_class)
        s = sqlite_wrapper(ifc_id, ifc_class, sqlite_store)
        object.__setattr__(self, "wrapped_data", e)
        object.__setattr__(self, "sqlite_wrapper", s)

    def id(self):
        return self.sqlite_wrapper.id

    def is_a(self, *args):
        return self.wrapped_data.is_a(*args)

    def __bool__(self):
        return True

    def __del__(self):
        pass

    def __getitem__(self, key):
        return self.__getattr__(list(self.sqlite_wrapper.attributes.keys())[key])

    def __setattr__(self, key, value):
        # query = f"UPDATE `{self.sqlite_wrapper.ifc_class}` SET `{key}`='' WHERE `ifc_id` = {self.sqlite_wrapper.id}"
        query = f"UPDATE `{self.sqlite_wrapper.ifc_class}` SET `{key}` = ? WHERE ifc_id = {self.sqlite_wrapper.id}"
        self.sqlite_wrapper.file.cursor.execute(query, (value,))
        self.sqlite_wrapper.file.db.commit()
        self.sqlite_wrapper.attribute_cache = {}

    def __getattr__(self, name):
        # print("*" * 100)
        # print("GETATTR", self.sqlite_wrapper.id, self.sqlite_wrapper.ifc_class, name)

        INVALID, FORWARD, INVERSE = range(3)
        attr_cat = self.wrapped_data.get_attribute_category(name)
        if attr_cat == FORWARD:
            if self.sqlite_wrapper.attribute_cache:
                # print(self.sqlite_wrapper.ifc_class)
                # print(self.sqlite_wrapper.attribute_cache)
                return self.sqlite_wrapper.attribute_cache[name]

            # print('first time for', self.sqlite_wrapper.ifc_class)

            # print("IT IS A FORWARD")
            query = f"SELECT * FROM {self.sqlite_wrapper.ifc_class} WHERE `ifc_id` = {self.sqlite_wrapper.id} LIMIT 1"
            self.sqlite_wrapper.file.cursor.execute(query)
            row = self.sqlite_wrapper.file.cursor.fetchone()

            for attribute in self.sqlite_wrapper.attributes.values():
                # attribute = self.sqlite_wrapper.attributes[name]
                aname = attribute.name()
                primitive = ifcopenshell.util.attribute.get_primitive_type(attribute)

                if not row or row[aname] is None:
                    self.sqlite_wrapper.attribute_cache[aname] = None
                elif primitive == "entity":
                    self.sqlite_wrapper.attribute_cache[aname] = self.sqlite_wrapper.file.by_id(row[aname])
                elif isinstance(primitive, tuple):
                    if isinstance(row[aname], int):
                        self.sqlite_wrapper.attribute_cache[aname] = self.sqlite_wrapper.file.by_id(row[aname])
                    else:
                        self.sqlite_wrapper.attribute_cache[aname] = self.unserialise_value(json.loads(row[aname]))
                else:
                    self.sqlite_wrapper.attribute_cache[aname] = row[aname]
                if isinstance(self.sqlite_wrapper.attribute_cache[aname], list):
                    self.sqlite_wrapper.attribute_cache[aname] = tuple(self.sqlite_wrapper.attribute_cache[aname])
            return self.sqlite_wrapper.attribute_cache[name]
        elif attr_cat == INVERSE:
            if self.sqlite_wrapper.inverse_attribute_cache:
                results = self.sqlite_wrapper.inverse_attribute_cache.get(name, None)
                if results is not None:
                    return results

            results = []

            query = f"SELECT inverses FROM {self.sqlite_wrapper.ifc_class} WHERE `ifc_id` = {self.sqlite_wrapper.id} LIMIT 1"
            self.sqlite_wrapper.file.cursor.execute(query)
            row = self.sqlite_wrapper.file.cursor.fetchone()
            if not row or not row[0]:
                self.sqlite_wrapper.inverse_attribute_cache[name] = tuple()
                return self.sqlite_wrapper.inverse_attribute_cache[name]

            attribute = self.sqlite_wrapper.inverse_attributes[name]
            entity_class = attribute.entity_reference().name()
            declaration = self.sqlite_wrapper.file.ifc_schema.declaration_by_name(entity_class)
            forward_name = attribute.attribute_reference().name()

            subtypes = [st.name() for st in ifcopenshell.util.schema.get_subtypes(declaration)]
            element_ids = json.loads(row[0])
            for element_id in element_ids:
                ifc_class = self.sqlite_wrapper.file.id_map[element_id]
                if ifc_class in subtypes:
                    potential_result = self.sqlite_wrapper.file.by_id(element_id)
                    forward_value = getattr(potential_result, forward_name, None)
                    if not forward_value:
                        pass
                    elif isinstance(forward_value, tuple):
                        if self.sqlite_wrapper.id in [e.id() for e in forward_value]:
                            results.append(potential_result)
                    elif forward_value.id() == self.sqlite_wrapper.id:
                        results.append(potential_result)

            self.sqlite_wrapper.inverse_attribute_cache[name] = tuple(results)
            return self.sqlite_wrapper.inverse_attribute_cache[name]

        raise AttributeError(
            "entity instance of type '%s' has no attribute '%s'" % (self.wrapped_data.is_a(True), name)
        )

    def unserialise_value(self, value):
        if isinstance(value, (tuple, list)):
            for i, value2 in enumerate(value):
                value[i] = self.unserialise_value(value2)
            return value
        elif isinstance(value, int):
            return self.sqlite_wrapper.file.by_id(value)
        elif isinstance(value, dict):
            value2 = ifcopenshell.create_entity(value["type"])
            value2[0] = value["value"]
            return value2
        return value

    def __eq__(self, other):
        if not isinstance(self, type(other)):
            return False
        elif None in (self.sqlite_wrapper.file, other.sqlite_wrapper.file):
            assert False  # not implemented
        if self.sqlite_wrapper.id:
            return self.sqlite_wrapper.id == other.sqlite_wrapper.id
        assert False  # not implemented

    def __hash__(self):
        if self.sqlite_wrapper.id:
            return hash((self.sqlite_wrapper.id, self.sqlite_wrapper.file.filepath))

    def get_info(self, include_identifier=True, recursive=False, return_type=dict, ignore=(), scalar_only=False):
        info = {"id": self.sqlite_wrapper.id, "type": self.sqlite_wrapper.ifc_class}
        if not self.sqlite_wrapper.attribute_cache:
            self.__getitem__(0)  # This will get all attributes
        info.update(self.sqlite_wrapper.attribute_cache)
        return info


class sqlite_wrapper:
    def __init__(self, ifc_id: int, ifc_class: str, sqlite_store: IfcSqlModel):
        self.id = ifc_id
        self.ifc_class = ifc_class
        self.file = sqlite_store
        self.attributes = sqlite_store.ifc_class_attributes[self.ifc_class]
        self.inverse_attributes = sqlite_store.ifc_class_inverse_attributes[self.ifc_class]
        self.attribute_cache = {}
        self.inverse_attribute_cache = {}

    def __repr__(self):
        return "todo"


def substitute_int_with_object_from_map(source_dict: dict, map_dict: dict) -> None:
    for key, value in source_dict.items():
        if isinstance(value, int):
            value_obj = map_dict.get(value)
            if value_obj is not None:
                substitute_int_with_object_from_map(value_obj, map_dict)
            source_dict[key] = value_obj
        elif isinstance(value, dict):
            substitute_int_with_object_from_map(value, map_dict)
        elif isinstance(value, list):
            for i, v in enumerate(value):
                if isinstance(v, int):
                    value_obj = map_dict.get(v)
                    if value_obj is not None:
                        substitute_int_with_object_from_map(value_obj, map_dict)
                    value[i] = value_obj
                elif isinstance(v, dict):
                    substitute_int_with_object_from_map(v, map_dict)
