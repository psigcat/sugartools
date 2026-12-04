from qgis.core import Qgis, QgsApplication, QgsTask, QgsProcessingFeedback, QgsProject, QgsSettings, QgsExpression, QgsVectorLayer, QgsPoint, QgsPointXY, QgsFeature, QgsGeometry, QgsFields, QgsField, QgsMapLayerProxyModel, QgsWkbTypes, QgsLayerTreeLayer, QgsGeometryValidator, QgsProviderRegistry
from qgis.gui import QgsExpressionBuilderDialog
from qgis.PyQt.QtCore import QCoreApplication, QEventLoop, QMetaType

import os
import processing
import numpy as np
from scipy.spatial import ConvexHull
import sqlite3
import math

try:
    # Qt6
    from PyQt6 import sip
except ImportError:
    # Qt5
    import sip


from .utils_database import utils_database
from .utils import utils

_EXCLUDE_USER_INPUT = getattr(
    QEventLoop, "ProcessEventsFlag", QEventLoop
).ExcludeUserInputEvents

FIELDS_MANDATORY_BLOCKS = ["blocks_db", "blocks_workspace"]
FIELDS_MANDATORY_PROCESS = ["blocks_workspace", "blocks_dib_pieza", "blocks_polygon_layer", "blocks_lines_layer", "blocks_3d_layer"]
POLYGON_LAYER_ID = "_2d"
LINE_LAYER_ID = "_lin2d"
THREED_LAYER_ID = "_3d"


class BlocksTool():
    def __init__(self, parent):
        """Constructor."""

        self.parent = parent
        self.databases = {}
        self.points_layer = None
        self._active_db_cfg = None

        self.utils = utils(self.parent)


    def _pump_ui(self):
        """Keep WaitingSpinner animating smoothly during main-thread loops."""
        if getattr(self.parent, "spinner", None) is not None:
            self.parent.spinner.pump()


    def _make_feedback(self) -> QgsProcessingFeedback:
        """Keep WaitingSpinner animating inside C++ processing.run() calls."""
        fb = QgsProcessingFeedback()
        if getattr(self.parent, "spinner", None) is not None:
            fb.progressChanged.connect(lambda _p: self.parent.spinner.pump())
        return fb


    def _query_rows_with_spinner(self, sql: str):
        """Run blocking SQL query in a worker QgsTask while pumping WaitingSpinner."""
        if not self._active_db_cfg:
            return self.blocks_db_obj.get_rows(sql)

        plugin_dir = self.parent.plugin_dir
        db_cfg = self._active_db_cfg
        state = {"done": False, "rows": None, "error": None}

        def _worker(task: QgsTask):
            worker_db = utils_database(plugin_dir, db_cfg)
            worker_db.open_database()
            return worker_db.get_rows(sql)

        def _on_done(exception, result=None):
            state["error"] = exception
            state["rows"] = result
            state["done"] = True

        task = QgsTask.fromFunction("Querying blocks database", _worker, on_finished=_on_done)
        QgsApplication.taskManager().addTask(task)

        while not state["done"]:
            self._pump_ui()
            QCoreApplication.processEvents(_EXCLUDE_USER_INPUT, 16)

        if state["error"] is not None:
            raise state["error"]

        return state["rows"]


    def setup(self):
        """ load initial parameters """

        self.parent.dlg.blocks_polygon_layer.setAllowEmptyLayer(True, "None")
        self.parent.dlg.blocks_lines_layer.setAllowEmptyLayer(True, "None")
        self.parent.dlg.blocks_3d_layer.setAllowEmptyLayer(True, "None")

        self.parent.dlg.blocks_draw_box.setEnabled(False)
        self.databases = self.utils.read_database_config()
        self.utils.fill_db_combo(self.parent.dlg.blocks_db, self.databases)
        self.preselect_layers()

        self.parent.dlg.blocks_filter_expr_btn.clicked.connect(self.open_expr_builder)
        self.parent.dlg.blocks_filter_expr_select_btn.clicked.connect(self.load_blocks)


    def reset_ui(self):
        """ reset UI """

        self.parent.dlg.blocks_filter_expr.setText(r""""dib_pieza" = '102'""")
        self.parent.dlg.blocks_dib_pieza.setText("")
        self.parent.dlg.blocks_draw_box.setEnabled(False)

        active_layer = self.parent.iface.activeLayer()

        if active_layer and active_layer.wkbType() in [QgsWkbTypes.Type.PointZ, QgsWkbTypes.Type.MultiPointZ]:
            self.parent.dlg.blocks_draw_box.setEnabled(True)
            self.parent.dlg.blocks_dib_pieza.setText(active_layer.name())


    def connect_db(self):
        """ get blocks from database """

        if not self.utils.check_mandatory_fields(FIELDS_MANDATORY_BLOCKS):
            return False

        if not self.parent.dlg.blocks_db.currentData()["value"]:
            self.parent.dlg.messageBar.pushMessage("Please select a database connection", level=Qgis.Warning, duration=3)
            return False

        # connect to database
        db = self.databases[self.parent.dlg.blocks_db.currentData()["value"]]
        self._active_db_cfg = db
        self.blocks_db_obj = utils_database(self.parent.plugin_dir, db)
        self.blocks_db = self.blocks_db_obj.open_database()

        return True


    def preselect_layers(self):
        """ preselect layers """

        for layer in QgsProject.instance().layerTreeRoot().children():
            if isinstance(layer, QgsLayerTreeLayer):
                layer_name = layer.layer().name()
                layer = QgsProject.instance().mapLayersByName(layer_name)[0]
                if POLYGON_LAYER_ID.lower() in layer_name.lower():
                    self.parent.dlg.blocks_polygon_layer.setLayer(layer)
                elif LINE_LAYER_ID.lower() in layer_name.lower():
                    self.parent.dlg.blocks_lines_layer.setLayer(layer)
                elif THREED_LAYER_ID.lower() in layer_name.lower():
                    self.parent.dlg.blocks_3d_layer.setLayer(layer)


    def load_blocks(self):
        """ read blocks from db and paint points """

        if getattr(self.parent, "spinner", None) is not None:
            self.parent.spinner.start()
        self._pump_ui()

        try:
            if not self.connect_db():
                self.parent.dlg.messageBar.pushMessage(f"No valid database connection!", level=Qgis.Warning, duration=3)
                return

            if not os.path.exists(self.parent.dlg.blocks_workspace.filePath()):
                self.parent.dlg.messageBar.pushMessage(f"No valid workspace path '{self.parent.dlg.blocks_workspace.filePath()}'", level=Qgis.Warning, duration=3)
                return

            if self.parent.dlg.blocks_filter_expr.text() == "":
                self.parent.dlg.messageBar.pushMessage(f"Expression empty, it's mandatory to use an expression like \"dib_pieza\" = '102'", level=Qgis.Warning, duration=3)
                return

            exp = QgsExpression(self.parent.dlg.blocks_filter_expr.text())

            if exp.hasParserError():
                raise Exception(exp.parserErrorString())

            if not exp.isValid():
                self.parent.dlg.messageBar.pushMessage(f"Expression not valid: '{exp.dump()}'", level=Qgis.Warning, duration=3)
                return

            # check if expression is valid
            sql = f"SELECT * FROM view_arcmap_edit WHERE {exp.dump()}"
            rows = self._query_rows_with_spinner(sql)
            if not rows or rows == None or len(rows) == 0:
                self.parent.dlg.messageBar.pushMessage(f"No registers for expression '{sql}'", level=Qgis.Warning)
                return

            dib_pieza = self.parent.dlg.blocks_filter_expr.text()
            # dib_pieza = dib_pieza.replace(r""""dib_pieza" = """, "")
            # dib_pieza = dib_pieza.replace("'", "").replace('"', "").strip()
            dib_pieza = utils.get_first_number(dib_pieza)
            self.parent.dlg.blocks_dib_pieza.setText(dib_pieza)

            self.draw_blocks(dib_pieza, rows)
            self.parent.dlg.blocks_draw_box.setEnabled(True)
            self.preselect_layers()

            self.parent.dlg.messageBar.pushMessage(f"Blocks selected", level=Qgis.Success)
        finally:
            if getattr(self.parent, "spinner", None) is not None:
                self.parent.spinner.stop()


    def open_expr_builder(self):
        """ open QGIS Query Builder"""

        expr_dialog = QgsExpressionBuilderDialog(self.parent.iface.activeLayer())
        if expr_dialog.exec():
            self.parent.dlg.blocks_filter_expr.setText(expr_dialog.expressionText())


    def draw_blocks(self, dib_pieza, rows):
        """ draw blocks from given database rows """

        self._pump_ui()
        layer_name = dib_pieza
        
        blocks_layer_uri = "PointZ?crs=epsg:25831&field=cod_pieza:integer&field=num_pieza:integer&field=nom_nivel:string(10)&field=cod_tnivel:string(2)&field=dib_pieza:string(10)"
        blocks_layer = QgsVectorLayer(blocks_layer_uri, layer_name, "memory")
        QgsProject.instance().addMapLayer(blocks_layer)

        blocks_layer.startEditing()

        for idx, row in enumerate(rows):
            if idx % 200 == 0:
                self._pump_ui()
            fields = QgsFields()
            fields.append(QgsField("cod_pieza", QMetaType.Int))
            fields.append(QgsField("num_pieza", QMetaType.Int))
            fields.append(QgsField("nom_nivel", QMetaType.QString))
            fields.append(QgsField("cod_tnivel", QMetaType.QString))
            fields.append(QgsField("dib_pieza", QMetaType.QString))
            feature = QgsFeature(fields)

            point = QgsPoint(row[4], row[5], row[6])
            geometry = QgsGeometry.fromPoint(point)
            feature.setGeometry(geometry)
            feature.setAttributes([row[0], row[1], row[2], row[3], row[12]])
            blocks_layer.addFeature(feature)

        blocks_layer.commitChanges()
        self._pump_ui()
        self.parent.iface.setActiveLayer(blocks_layer)
        self.parent.iface.zoomToActiveLayer()

        symbology_path = os.path.join(self.parent.utils.get_path_qml(), "blocks_points.qml")
        blocks_layer.loadNamedStyle(symbology_path)

        self.utils.save_layer_gpkg(blocks_layer, os.path.join(self.parent.dlg.blocks_workspace.filePath(), "helper"))
        self._pump_ui()

        self.points_layer = blocks_layer


    def process_blocks(self):
        """ get blocks from database """

        if not self.utils.check_mandatory_fields(FIELDS_MANDATORY_PROCESS):
            return False

        try:
            dib_pieza = int(self.parent.dlg.blocks_dib_pieza.text())
        except ValueError:
            self.parent.dlg.messageBar.pushMessage(f"dib_pieza has to be of type int", level=Qgis.Critical, duration=10)
            return

        if self.points_layer and sip.isdeleted(self.points_layer):
            self.parent.dlg.messageBar.pushMessage(f"No block points available, load blocks first (or select points layer with name <dib_pieza> if available) in order to draw a polygon.", level=Qgis.Critical, duration=10)
            return

        if self.points_layer is None:
            active_layer = self.parent.iface.activeLayer()

            if not active_layer or active_layer.name() != dib_pieza:
                self.parent.dlg.messageBar.pushMessage(f"No block points available, select blocks first in order to draw a polygon.", level=Qgis.Critical, duration=3)
                return

            self.points_layer = active_layer

        if self.points_layer.wkbType() not in [QgsWkbTypes.Type.PointZ, QgsWkbTypes.Type.MultiPointZ]:
            self.parent.dlg.messageBar.pushMessage(f"The active layer is not a PointZ or MultiPointZ layer.", level=Qgis.Critical, duration=3)
            return

        if getattr(self.parent, "spinner", None) is not None:
            self.parent.spinner.start()
        self._pump_ui()

        try:
            convex_hull = self.get_convex_hull()
            self.draw_polygon(convex_hull)
            self.draw_line(convex_hull)
            
            if not self.draw_polygon3d():
                self.parent.dlg.messageBar.pushMessage(f"Polygons and lines written to selected layers, but not polygons3d", level=Qgis.Success)
                return

            self.parent.dlg.messageBar.pushMessage(f"Polygons, lines and polygons3d written to selected layers", level=Qgis.Success)

            # reset for next round of loading points and drawing forms
            self.parent.dlg.blocks_draw_box.setEnabled(False)

            # remove previously imported points layer if exists
            QgsProject.instance().removeMapLayer(self.points_layer)
        finally:
            if getattr(self.parent, "spinner", None) is not None:
                self.parent.spinner.stop()

            # close dialog
            #self.parent.dlg.close()


    def get_convex_hull(self):
        """ get convex hull from points layer """

        self._pump_ui()
        params = {
            'INPUT': self.points_layer,
            #'FIELD': 'dib_pieza',
            'TYPE': 3,
            'OUTPUT': 'TEMPORARY_OUTPUT'
        }
        result = processing.run("qgis:minimumboundinggeometry", params, feedback=self._make_feedback())
        self._pump_ui()

        layer = result['OUTPUT']

        # insert field dib_pieza as id_bloque
        layer.startEditing()
        new_field = QgsField("id_bloque", QMetaType.QString)
        layer.dataProvider().addAttributes([new_field])
        layer.updateFields()

        field_index_id = layer.fields().indexFromName("id_bloque")
        feature = list(layer.getFeatures())[0]
        layer.changeAttributeValue(feature.id(), field_index_id, self.parent.dlg.blocks_dib_pieza.text())
        
        field_index_area = layer.fields().indexFromName("area")
        if field_index_area != -1:
            layer.renameAttribute(field_index_area, 'SHAPE_Area')

        field_index_permiter = layer.fields().indexFromName("perimeter")
        if field_index_permiter != -1:
            layer.renameAttribute(field_index_permiter, 'SHAPE_Length')

        # recalculate SHAPE_Length and SHAPE_Area
        feature = list(layer.getFeatures())[0]
        self.utils.recalculate_shape_feature(layer, feature, field_index_permiter, field_index_area)

        layer.commitChanges()
        self._pump_ui()

        return layer


    def draw_polygon(self, convex_hull):
        """ draw polygon from convex hull """

        self._pump_ui()
        polygon_layer = self.parent.dlg.blocks_polygon_layer.currentLayer()
        if polygon_layer is None:
            return

        # save layer before processing
        if polygon_layer.isEditable():
            polygon_layer.commitChanges()
            #polygon_layer.rollBack()

        if not polygon_layer or polygon_layer.wkbType() != QgsWkbTypes.Type.MultiPolygon:
            self.parent.dlg.messageBar.pushMessage(f"The active layer is not a MultiPolygon layer.", level=Qgis.Critical, duration=3)
            return

        write_layer = convex_hull

        # smooth polygon
        if self.parent.dlg.blocks_smooth_polygons.isChecked():
            params = {
                'INPUT': write_layer,
                'ITERATIONS': 1,
                'OFFSET': 0.25,
                'MAX_ANGLE': 180,
                'OUTPUT': 'TEMPORARY_OUTPUT'
            }
            result = processing.run("native:smoothgeometry", params, feedback=self._make_feedback())
            write_layer = result['OUTPUT']

        # write output to selected layer
        params = {
            #'SOURCE_LAYER': layer,
            'SOURCE_LAYER': write_layer,
            'SOURCE_FIELD': '',
            'TARGET_LAYER': self.parent.dlg.blocks_polygon_layer.currentText(),
            'TARGET_FIELD': '',
            'ACTION_ON_DUPLICATE': 0
        }
        processing.run("etl_load:appendfeaturestolayer", params, feedback=self._make_feedback())
        self._pump_ui()


    def draw_line(self, convex_hull):
        """ draw line strictly in 2D (MultiLineString) """

        self._pump_ui()
        line_layer = self.parent.dlg.blocks_lines_layer.currentLayer()
        if line_layer is None:
            return

        # save layer before processing
        if line_layer.isEditable():
            line_layer.commitChanges()

        if not line_layer or line_layer.wkbType() != QgsWkbTypes.Type.MultiLineString:
            self.parent.dlg.messageBar.pushMessage(f"The active layer is not a MultiLineString layer.", level=Qgis.Critical, duration=3)
            return

        top_points = self.get_points_top_3d()
        if not top_points:
            return

        # Pass to the updated purely 2D function
        line_features = self.get_points_random_2d(convex_hull, top_points)

        # create strictly 2D line layer
        line_layer_uri = "MultiLineString?crs=epsg:25831&field=id_bloque:string(10)&field=SHAPE_Length:real"
        line_layer = QgsVectorLayer(line_layer_uri, "linestring", "memory")

        line_layer.startEditing()

        # 1. Create a 2D line connecting the 3 highest Z points
        feature = QgsFeature()
        
        # Strip Z values using QgsPointXY
        p1 = QgsPointXY(top_points[1].x(), top_points[1].y())
        p0 = QgsPointXY(top_points[0].x(), top_points[0].y())
        p2 = QgsPointXY(top_points[2].x(), top_points[2].y())
        
        # Use fromMultiPolylineXY to guarantee a MultiLineString without Z
        geom = QgsGeometry.fromMultiPolylineXY([[p1, p0, p2]])
        feature.setGeometry(geom)
        
        shape_length = round(geom.length() / 1000, 2)
        feature.setAttributes([self.parent.dlg.blocks_dib_pieza.text(), shape_length])
        line_layer.addFeature(feature)

        # 2. Add purely 2D lines from each of these points to closest points on the convex hull
        for line_feature in line_features:
            line_layer.addFeature(line_feature)

        line_layer.commitChanges()

        # write output to selected layer
        params = {
            'SOURCE_LAYER': line_layer,
            'SOURCE_FIELD': '',
            'TARGET_LAYER': self.parent.dlg.blocks_lines_layer.currentText(),
            'TARGET_FIELD': '',
            'ACTION_ON_DUPLICATE': 0
        }
        processing.run("etl_load:appendfeaturestolayer", params, feedback=self._make_feedback())
        self._pump_ui()


    def get_points_random_2d(self, convex_hull, top_points):
        """ get 3 points from convex hull closest to top_points and make purely 2D lines """

        hull_features = [f.geometry() for f in convex_hull.getFeatures()]

        # Extract convex hull points
        convex_hull_points = []
        for geom in hull_features:
            if geom.isMultipart():
                convex_hull_points.extend(geom.asMultiPolygon()[0][0])
            else:
                convex_hull_points.extend(geom.asPolygon()[0])

        # Convert convex hull points strictly to QgsPointXY (No Z dimension)
        convex_hull_points_xy = [QgsPointXY(hp.x(), hp.y()) for hp in convex_hull_points]

        # Compute convex hull centroid
        sum_x = sum(p.x() for p in convex_hull_points_xy)
        sum_y = sum(p.y() for p in convex_hull_points_xy)
        centroid = QgsPointXY(sum_x / len(convex_hull_points_xy), sum_y / len(convex_hull_points_xy))

        # Function to compute angle from centroid
        def compute_angle(p):
            return math.degrees(math.atan2(p.y() - centroid.y(), p.x() - centroid.x())) % 360
        
        # Assign hull points to 3 angle groups (0-120, 120-240, 240-360)
        hull_sections = {0: [], 1: [], 2: []}
        for p in convex_hull_points_xy:
            angle = compute_angle(p)
            section = int(angle // 120)
            hull_sections[section].append(p)

        if not all(hull_sections.values()):
            print("Not enough convex hull points in each section!")
            return []

        used_sections = set()
        line_features = []
        for idx, pt_3d in enumerate(top_points):
            # Extract planar 2D coordinate from the 3D top point
            p_xy = QgsPointXY(pt_3d.x(), pt_3d.y())

            available_sections = [s for s in [0, 1, 2] if s not in used_sections]
            if not available_sections:
                self.parent.dlg.messageBar.pushMessage(f"Not enough distinct hull sections!", level=Qgis.Critical, duration=3)
                break

            best_section = min(available_sections, key=lambda s: min(p_xy.distance(hp) for hp in hull_sections[s]))
            closest_hull_point = min(hull_sections[best_section], key=lambda hp: p_xy.distance(hp))
            used_sections.add(best_section)

            # avoid making line between two identical points
            if p_xy.x() != closest_hull_point.x() and p_xy.y() != closest_hull_point.y():
                line_feature = QgsFeature()
                
                # Create MultiLineString geometry strictly in 2D
                geom = QgsGeometry.fromMultiPolylineXY([[p_xy, closest_hull_point]])
                line_feature.setGeometry(geom)
                
                # Assign both mandatory attributes matching your MultiLineString layer schema
                shape_length = round(geom.length() / 1000, 2)
                line_feature.setAttributes([self.parent.dlg.blocks_dib_pieza.text(), shape_length])
                line_features.append(line_feature)

        return line_features


    def draw_line_old(self, convex_hull):
        """ draw line """

        line_layer = self.parent.dlg.blocks_lines_layer.currentLayer()
        if line_layer is None:
            return

        # save layer before processing
        if line_layer.isEditable():
            line_layer.commitChanges()
            #line_layer.rollBack()

        if not line_layer or line_layer.wkbType() != QgsWkbTypes.Type.MultiLineString:
            self.parent.dlg.messageBar.pushMessage(f"The active layer is not a MultiLineString layer.", level=Qgis.Critical, duration=3)
            return

        top_points = self.get_points_top_3d()
        line_features = self.get_points_random_3d(convex_hull, top_points)

        if not top_points:
            return

        # create line layer
        line_layer_uri = "MultiLineString?crs=epsg:25831&field=id_bloque:string(10)&field=SHAPE_Length:real"
        line_layer = QgsVectorLayer(line_layer_uri, "linestring", "memory")

        line_layer.startEditing()

        # Create a line connecting the 3 highest Z points
        feature = QgsFeature()
        geom = QgsGeometry.fromPolyline([top_points[1], top_points[0], top_points[2]])
        feature.setGeometry(geom)
        shape_length = round(geom.length()/1000, 2)
        feature.setAttributes([self.parent.dlg.blocks_dib_pieza.text(), shape_length])
        line_layer.addFeature(feature)

        # Add lines from each of this points to closest points on convex hull
        for line_feature in line_features:
            #print(line_feature.geometry().asWkt(2))
            line_layer.addFeature(line_feature)

        line_layer.commitChanges()
        
        # Add the new layer to the project
        #QgsProject.instance().addMapLayer(line_layer)

        # write output to selected layer
        params = {
            'SOURCE_LAYER': line_layer,
            'SOURCE_FIELD': '',
            'TARGET_LAYER': self.parent.dlg.blocks_lines_layer.currentText(),
            'TARGET_FIELD': '',
            'ACTION_ON_DUPLICATE': 0
        }
        processing.run("etl_load:appendfeaturestolayer", params, feedback=self._make_feedback())

        #QgsProject.instance().removeMapLayer(line_layer)


    def get_points_top_3d(self):
        """ get 3 points with highest Z values """

        self._pump_ui()
        # Extract features and sort by Z value
        features = [f for f in self.points_layer.getFeatures()]

        # Sort features by Z values in descending order
        features.sort(key=lambda f: f.geometry().constGet().z(), reverse=True)

        # Get the top 3 points with Z values
        top_points = [f.geometry().vertexAt(0) for f in features[:3]]

        if len(top_points) < 3:
            self.parent.dlg.messageBar.pushMessage(f"Not enough points in the layer, minimum 3.", level=Qgis.Critical, duration=3)
            return None

        return top_points


    def get_points_random_3d(self, convex_hull, top_points):
        """ get 3 points from convex hull closest to top_points and make line """

        hull_features = [f.geometry() for f in convex_hull.getFeatures()]

        # Extract convex hull points
        convex_hull_points = []
        for geom in hull_features:
              # Extract outer ring
            if geom.isMultipart():
                convex_hull_points.extend(geom.asMultiPolygon()[0][0])
            else:
                convex_hull_points.extend(geom.asPolygon()[0])

        # Convert convex hull points to QgsPoint to match Z-enabled points
        convex_hull_points = [QgsPoint(hp.x(), hp.y(), 0) for hp in convex_hull_points]

        # Compute convex hull centroid
        sum_x = sum(p.x() for p in convex_hull_points)
        sum_y = sum(p.y() for p in convex_hull_points)
        centroid = QgsPoint(sum_x / len(convex_hull_points), sum_y / len(convex_hull_points), 0)

        # Function to compute angle from centroid
        def compute_angle(p):
            return math.degrees(math.atan2(p.y() - centroid.y(), p.x() - centroid.x())) % 360
        
        # Assign hull points to 3 angle groups (0-120, 120-240, 240-360)
        hull_sections = {0: [], 1: [], 2: []}
        for p in convex_hull_points:
            angle = compute_angle(p)
            section = int(angle // 120)  # Determine which third it belongs to
            hull_sections[section].append(p)

        if not all(hull_sections.values()):
            print("Not enough convex hull points in each section!")
            return None

        used_sections = set()
        line_features = []
        for idx, p in enumerate(top_points):
            # Select a section not already used
            available_sections = [s for s in [0, 1, 2] if s not in used_sections]
            if not available_sections:
                self.parent.dlg.messageBar.pushMessage(f"Not enough distinct hull sections!", level=Qgis.Critical, duration=3)
                break

            # Choose the closest hull point from an available section
            best_section = min(available_sections, key=lambda s: min(p.distance(hp) for hp in hull_sections[s]))
            closest_hull_point = min(hull_sections[best_section], key=lambda hp: p.distance(hp))
            used_sections.add(best_section)  # Mark this section as used

            # avoid making line between two identical points
            if p.x() != closest_hull_point.x() and p.y() != closest_hull_point.y():

                # Create a line feature
                #p = QgsPoint(p.x(), p.y(), 0)
                line_feature = QgsFeature()
                line_feature.setGeometry(QgsGeometry.fromPolyline([p, closest_hull_point]))
                line_feature.setAttributes([self.parent.dlg.blocks_dib_pieza.text()])
                line_features.append(line_feature)

        return line_features


    def draw_polygon3d(self):
        """ draw 3d convex hull and append directly to the target layer provider """

        self._pump_ui()
        threed_layer = self.parent.dlg.blocks_3d_layer.currentLayer()
        if threed_layer is None:
            return

        if not threed_layer or threed_layer.wkbType() != QgsWkbTypes.Type.MultiPolygonZ:
            self.parent.dlg.messageBar.pushMessage(f"The active layer is not a MultiPolygonZ layer.", level=Qgis.Critical, duration=3)
            return False

        points = self.get_points_3d()

        if not points or len(points) < 4:
            self.parent.dlg.messageBar.pushMessage(f"A 3D convex hull requires at least 4 unique points.", level=Qgis.Critical, duration=3)
            return False

        points_array = np.array(points)
        hull = ConvexHull(points_array)
        self._pump_ui()

        # GeometryCollection Z WKT construction
        polygon_components = [] # List to hold the WKT for each component: '((ring))'

        # Iterate through hull simplices (triangular faces)
        for idx, simplex in enumerate(hull.simplices):
            if idx % 250 == 0:
                self._pump_ui()
            ring_points_wkt = []
            for i in simplex:
                x, y, z = points_array[i]
                ring_points_wkt.append(f"{x} {y} {z}") 

            # Close the ring
            ring_points_wkt.append(ring_points_wkt[0])

            # Component format for MultiPolygon Z is ((ring))
            component_wkt = f"(({', '.join(ring_points_wkt)}))"
            polygon_components.append(component_wkt)

        # 3. Combine components into the final WKT
        # WKT format: MULTIPOLYGON Z (((r1)), ((r2)), ...)
        merged_wkt = f"MULTIPOLYGON Z ({', '.join(polygon_components)})"

        # Parse the final WKT string
        merged_geom = QgsGeometry.fromWkt(merged_wkt)
        self._pump_ui()

        if not merged_geom or merged_geom.isEmpty():
            self.parent.dlg.messageBar.pushMessage(f"CRITICAL ERROR: Failed to parse GEOMETRYCOLLECTION Z WKT.", level=Qgis.Critical, duration=3)
            return False

        # Append to Target Layer Provider
        provider = threed_layer.dataProvider()
        new_feature = QgsFeature(threed_layer.fields())
        new_feature.setGeometry(merged_geom)
        dib_pieza = self.parent.dlg.blocks_dib_pieza.text()

        # Find the field indices based on the target layer's field names
        fid_field_idx = threed_layer.fields().indexFromName('fid')
        id_bloque_field_idx = threed_layer.fields().indexFromName('id_bloque')
        id_volume_field_idx = threed_layer.fields().indexFromName('SHAPE_volume')

        # Ensure attributes are set correctly for the target layer's schema
        if fid_field_idx != -1:
            all_fids = list(provider.allFeatureIds())
            max_fid = max(all_fids) if all_fids else 0
            new_feature[fid_field_idx] = max_fid + 1
        if id_bloque_field_idx != -1:
            new_feature[id_bloque_field_idx] = dib_pieza
        if id_volume_field_idx != -1:
            new_feature[id_volume_field_idx] = self.utils.calculate_multipolygon_z_volume(merged_geom)
            self._pump_ui()

        threed_layer.startEditing()
        success = provider.addFeatures([new_feature])

        if success:
            threed_layer.commitChanges()
            self.parent.dlg.messageBar.pushMessage(f"SUCCESS: Feature successfully appended to GeoPackage layer '{threed_layer.name()}' via data provider.", level=Qgis.Success, duration=3)
            threed_layer.triggerRepaint()
            self._pump_ui()
            return True
        else:
            threed_layer.rollBack()
            self.parent.dlg.messageBar.pushMessage(f"FAILURE: Provider failed to add feature. The GeoPackage rejected the geometry during the edit commit.", level=Qgis.Critical, duration=3)
            return False


    def all_points_valid(self):
        """ check if all points have valid dib_pieza """

        for feature in self.points_layer.getFeatures():
            attr = feature.attributes()

            if attr[4] != self.parent.dlg.blocks_dib_pieza.text():
                return False

        return True


    def get_points_3d(self):
        """ get all points from PointZ vector layer """

        self._pump_ui()
        points = []
        # Define the acceptable WKB types for points
        point_types = [QgsWkbTypes.Type.Point, QgsWkbTypes.Type.PointZ, QgsWkbTypes.Type.MultiPoint, QgsWkbTypes.Type.MultiPointZ]

        for idx, feature in enumerate(self.points_layer.getFeatures()):
            if idx % 500 == 0:
                self._pump_ui()
            geom = feature.geometry()
            wkb_type = geom.wkbType()
            
            # 1. Skip the feature if it's not a point or multipoint type
            if wkb_type not in point_types:
                # print(f"Skipping non-point geometry type: {QgsWkbTypes.displayString(wkb_type)}")
                continue

            # 2. Handle MultiPoint/MultiPointZ features
            if geom.isMultipart():
                # Safe call to asMultiPoint() because we checked the type above
                for pt in geom.asMultiPoint():
                    # Check for 3D capability using pt.is3D()
                    if pt.is3D():
                        points.append((pt.x(), pt.y(), pt.z()))
            # 3. Handle single Point/PointZ features
            else:
                pt = geom.constGet()
                # Ensure the point is 3D before extracting coordinates
                if pt.is3D():
                    points.append((pt.x(), pt.y(), pt.z()))

        return points


    def get_points_2d(self):
        """ get all points from PointZ vector layer """

        points_2d = []
        for idx, feature in enumerate(self.points_layer.getFeatures()):
            if idx % 500 == 0:
                self._pump_ui()
            geom = feature.geometry()
            points = [geom.asPoint()]
            for pt in points:
                points_2d.append(QgsGeometry.fromPointXY(pt))  # Removes Z dimension

        return points_2d