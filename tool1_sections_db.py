from qgis.PyQt.QtCore import Qt, QCoreApplication, QEventLoop
from qgis.PyQt.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QCheckBox, QLabel, QScrollArea
from qgis.gui import QgsExpressionBuilderDialog
from qgis.core import (
    Qgis, QgsApplication, QgsTask, QgsProject, QgsVectorLayer, QgsDataSourceUri,
    QgsSymbol, QgsMarkerSymbol, QgsSimpleFillSymbolLayer, QgsRendererCategory,
    QgsCategorizedSymbolRenderer, QgsLayerTreeLayer, QgsLayerTreeNode,
    QgsLayerTreeGroup, QgsExpressionContextUtils, QgsFeatureRequest,
    QgsExpressionContext, QgsProviderRegistry, QgsFeature, QgsLayout,
    QgsExpression, QgsWkbTypes, QgsCoordinateReferenceSystem, QgsGeometry, QgsPointXY, QgsProcessingFeedback
)

import math
import os
import processing
import urllib.parse
from datetime import datetime

from .utils import utils
from .utils_3d import utils_3d
from .utils_database import utils_database

_EXCLUDE_USER_INPUT = getattr(QEventLoop, "ProcessEventsFlag", QEventLoop).ExcludeUserInputEvents

FIELDS_MANDATORY = ["sections_db", "workspace_db", "sections_thickness_db"]
COMBO_SELECT = "(Select)"
COORDX = "coord_x"
COORDY = "coord_y"
COORDZ = "coord_z"
COORDX_NEG = "coord_x_neg"
COORDY_NEG = "coord_y_neg"
MATERIA_SELECTED = ['muestras', 'sedimento', 'no coordenad']
TABLE_NAME = 'view_secciones'
ORTO = "sec_orthogonal"
OBLI = "sec_oblique"
EXT_ROTATED = "_rotated"


class SectionsDbTool():
    def __init__(self, parent):
        """Constructor."""

        self.parent = parent
        self.databases = {}
        self.workspace_path = None
        self._db_load_task = None  # Keep reference so Python GC doesn't destroy running QgsTask

        self.utils = utils(self.parent)
        self.utils_3d = utils_3d(self.parent)


    def _pump_ui(self):
        if getattr(self.parent, "spinner", None) is not None:
            self.parent.spinner.pump()

    def _make_feedback(self) -> QgsProcessingFeedback:
        fb = QgsProcessingFeedback()
        if getattr(self.parent, "spinner", None) is not None:
            fb.progressChanged.connect(lambda _p: self.parent.spinner.pump())
        return fb


    def setup(self):
        """ load initial parameters """

        self.ortho_or_oblique()
        self.points_or_blocks()
        self.fill_symbology()
        self.fill_symbology_overlay()
        self.set_angle()

        self.databases = self.utils.read_database_config()
        self.utils.fill_db_combo(self.parent.dlg.sections_db, self.databases)

        self.parent.dlg.sections_db.currentIndexChanged.connect(self.sections_db_loaded)
        self.parent.dlg.delimitation_db.currentIndexChanged.connect(
            lambda: self.get_limit_area(self.parent.dlg.delimitation_db.currentText())
        )
        self.parent.dlg.filter_expr_btn_db.clicked.connect(self.open_expr_builder)

        self.parent.dlg.anchorpoint_x1_db.valueChanged.connect(lambda:self.set_angle())
        self.parent.dlg.anchorpoint_y1_db.valueChanged.connect(lambda:self.set_angle())
        self.parent.dlg.anchorpoint_x2_db.valueChanged.connect(lambda:self.set_angle())
        self.parent.dlg.anchorpoint_y2_db.valueChanged.connect(lambda:self.set_angle())
        #self.parent.dlg.anchorpoint_angle_db.valueChanged.connect(lambda:self.reset_anchorpoint2())


    def ortho_or_oblique(self):
        """ select type of distribution """

        isOrthogonal = self.parent.dlg.radioDistOrthogonal_db.isChecked()
        self.parent.dlg.radioPoints_db.setChecked(True)
        self.parent.dlg.radioBlocks_db.setEnabled(True)
        self.parent.dlg.radioPointsBlocks_db.setEnabled(True)
        self.parent.dlg.groupAnchorpoints_db.setVisible(not isOrthogonal)
        self.parent.dlg.sectionsBox_db.setEnabled(isOrthogonal)
        self.parent.dlg.groupLimitProjection_db.setEnabled(isOrthogonal)


    def points_or_blocks(self):
        """ select type of symbology """

        paint_points = self.parent.dlg.radioPoints_db.isChecked() or self.parent.dlg.radioPointsBlocks_db.isChecked()

        self.parent.dlg.groupBoxPoints_db.setVisible(paint_points)
        self.parent.dlg.groupBoxBlocks_db.setVisible(self.parent.dlg.radioBlocks_db.isChecked() or self.parent.dlg.radioPointsBlocks_db.isChecked())

        self.parent.dlg.labelSymbology_db.setVisible(paint_points)
        self.parent.dlg.symbology_db.setVisible(paint_points)


    def get_workspace(self, folder=False):
        """Update the absolute workspace path."""
        path = self.parent.dlg.workspace_db.filePath()
        cave = self.parent.dlg.sections_db.currentData()["value"]
        xmin = int(self.parent.dlg.limit_xmin_db.value())
        xmax = int(self.parent.dlg.limit_xmax_db.value())
        ymin = int(self.parent.dlg.limit_ymin_db.value())
        ymax = int(self.parent.dlg.limit_ymax_db.value())
        thickness = int(self.parent.dlg.sections_thickness_db.value())
        limit = f"{xmin}_{xmax}_{ymin}_{ymax}"
        date = str(datetime.now().replace(microsecond=0))
        date = date.replace(" ", "_").replace(":", "-")
        sec_folder = f"Sec_{cave}_{thickness}_{limit}_{date}"
        
        if folder:
            path = os.path.join(path, folder)

        return os.path.join(path, sec_folder)


    def fill_symbology(self):
        """ show all symbologies (but starting with levels) in combobox """

        symbology_path = self.parent.utils.get_path_qml()
        self.fill_symbology_files(self.parent.dlg.symbology_db, "levels", symbology_path)


    def fill_symbology_overlay(self):
        """ show all symbologies (but starting with overlay) in combobox """

        symbology_path = self.parent.utils.get_path_qml()
        self.fill_symbology_files(self.parent.dlg.symbology_overlay_db, "overlay", symbology_path)


    def fill_symbology_files(self, widget, filter, symbology_path):
        """ show all symbologies in combobox """

        widget.clear()
        widget.addItem(COMBO_SELECT)

        symbology_files = [f for f in os.listdir(symbology_path) if os.path.isfile(os.path.join(symbology_path, f)) and f.startswith(filter)]
        symbology_files.sort()
        for file in symbology_files:
            widget.addItem(file)


    def open_expr_builder(self):
        """ open QGIS Query Builder"""

        expr_dialog = QgsExpressionBuilderDialog(self.parent.iface.activeLayer())
        if expr_dialog.exec():
            self.parent.dlg.filter_expr_db.setText(expr_dialog.expressionText())


    def connect_db(self):
        """ make db connection """

        if not self.parent.dlg.sections_db.currentData() or not self.parent.dlg.sections_db.currentData()["value"]:
            self.parent.dlg.messageBar.pushMessage("Please select a database connection", level=Qgis.Warning, duration=3)
            return False

        # connect to database
        db = self.databases[self.parent.dlg.sections_db.currentData()["value"]]
        self.dblayer_db_obj = utils_database(self.parent.plugin_dir, db)
        self.dblayer_db = self.dblayer_db_obj.open_database()

        return True


    def sections_db_loaded(self):
        """ trigger heavy DB metadata queries in background QgsTask so spinner moves freely """

        if not self.connect_db():
            return

        db_cfg = self.databases[self.parent.dlg.sections_db.currentData()["value"]]
        plugin_dir = self.parent.plugin_dir

        self.parent.dlg.delimitation_db.blockSignals(True)
        self.parent.dlg.delimitation_db.clear()
        self.parent.dlg.delimitation_db.addItem("None")
        self.parent.dlg.delimitation_db.blockSignals(False)
        self.parent.dlg.delimitation_db.setEnabled(False)

        self.parent.spinner.start()

        def _fetch_metadata(task: QgsTask):
            # Dedicated connection inside worker thread -> 100% smooth 60 FPS spinner!
            worker_db = utils_database(plugin_dir, db_cfg)
            worker_db.open_database()

            delim_rows = worker_db.get_rows("SELECT nom_acotacion FROM acotacion_areas") or []
            minmax_rows = worker_db.get_rows(
                f"SELECT MIN({COORDX}), MIN({COORDY}), MAX({COORDX}), MAX({COORDY}) FROM {TABLE_NAME}"
            ) or []
            mat_rows = worker_db.get_rows(f"SELECT distinct(nom_cmateria) FROM {TABLE_NAME}") or []

            return {
                "delimitations": [str(r[0]) for r in delim_rows],
                "minmax": list(minmax_rows[0]) if minmax_rows else [0, 0, 0, 0],
                "materials": [str(r[0]) for r in mat_rows],
            }

        def _on_metadata_ready(exception, data=None):
            self.parent.spinner.stop()
            if exception is not None or data is None:
                self.parent.dlg.messageBar.pushMessage(
                    f"Database query error: {exception}", level=Qgis.Critical, duration=5
                )
                return

            if data["delimitations"]:
                self.parent.dlg.delimitation_db.blockSignals(True)
                for name in data["delimitations"]:
                    self.parent.dlg.delimitation_db.addItem(name)
                self.parent.dlg.delimitation_db.blockSignals(False)
                self.parent.dlg.delimitation_db.setEnabled(True)

            self.populate_projection_area(data["minmax"])
            self.populate_cmateria(data["materials"])
            isOrthogonal = self.parent.dlg.radioDistOrthogonal_db.isChecked()
            self.parent.dlg.groupLimitProjection_db.setEnabled(isOrthogonal)

        self._db_load_task = QgsTask.fromFunction(
            "Loading section database metadata",
            _fetch_metadata,
            on_finished=_on_metadata_ready,
        )
        QgsApplication.taskManager().addTask(self._db_load_task)


    def get_delimitation(self):
        """ get nom_acotacion from db connection """

        sql_query = """
            SELECT nom_acotacion
            FROM acotacion_areas
        """

        records = self.dblayer_db_obj.get_rows(sql_query)
        if records:
            self.parent.dlg.delimitation_db.blockSignals(True)
            for row in records:
                name = str(row[0])
                self.parent.dlg.delimitation_db.addItem(name)
            self.parent.dlg.delimitation_db.blockSignals(False)
            self.parent.dlg.delimitation_db.setEnabled(True)
            return

        self.parent.dlg.delimitation_db.setEnabled(False)


    def get_xy_minmax(self):
        """ get x and y minimum and maximums from db connection """

        sql_query = f"""
            SELECT MIN({COORDX}), MIN({COORDY}), MAX({COORDX}), MAX({COORDY})
            FROM {TABLE_NAME}
        """

        records = self.dblayer_db_obj.get_rows(sql_query)
        if records:
            for row in records:
                self.populate_projection_area(row)
                return

        self.populate_projection_area([0, 0, 0, 0])


    def get_limit_area(self, name=None):
        """ get acotacion_areas values from db connection """

        if not name or name == "None":
            self.get_xy_minmax()
            return

        sql_query = """
            SELECT coord_x_min, coord_x_max, coord_y_min, coord_y_max
            FROM acotacion_areas
        """

        if name is not None:
            sql_query += f"""
                WHERE nom_acotacion = "{name}"
            """

        records = self.dblayer_db_obj.get_rows(sql_query)
        if records:
            for row in records:
                self.populate_projection_area(row)
                return

        self.populate_projection_area([0, 0, 0, 0])


    def populate_projection_area(self, row: list):
        """ populate projection_area fields """

        self.parent.dlg.limit_xmin_db.setValue(row[0] or 0)
        self.parent.dlg.limit_xmax_db.setValue(row[1] or 0)
        self.parent.dlg.limit_ymin_db.setValue(row[2] or 0)
        self.parent.dlg.limit_ymax_db.setValue(row[3] or 0)

        self.parent.dlg.groupLimitProjection_db.setEnabled(True)


    def get_cmateria_values(self):
        """ get all unique values from column nom_cmateria """

        sql_query = f"""
            SELECT distinct(nom_cmateria) 
            FROM {TABLE_NAME}
        """

        records = self.dblayer_db_obj.get_rows(sql_query)
    
        unique_materials = []

        if records:
            for row in records:
                unique_materials.append(str(row[0]))

        self.populate_cmateria(unique_materials)


    def populate_cmateria(self, items_list: list):
        """ populate list of nom_cmateria """

        container_widget = QWidget()
        container_layout = QVBoxLayout(container_widget)
        
        container_layout.setContentsMargins(0, 0, 0, 0)
        container_layout.setSpacing(2)
        
        for item_text in items_list:
            row_layout = QHBoxLayout()
            
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(5)
            
            checkbox = QCheckBox()
            label = QLabel(item_text)
            
            if item_text in MATERIA_SELECTED:
                checkbox.setChecked(True)
                
            row_layout.addWidget(checkbox)
            row_layout.addWidget(label)
            row_layout.addStretch()

            container_layout.addLayout(row_layout)
            
        container_layout.addStretch()
        
        self.parent.dlg.nom_cmateria_list.setWidget(container_widget)
        self.parent.dlg.nom_cmateria_list.setWidgetResizable(True)


    def get_selected_materials(self):
        """ Extract text of selected items from the QScrollArea """

        selected_materials = []
        container_widget = self.parent.dlg.nom_cmateria_list.widget()
        if not container_widget:
            return selected_materials
            
        container_layout = container_widget.layout()
        if not container_layout:
            return selected_materials
            
        for i in range(container_layout.count()):
            row_item = container_layout.itemAt(i)
            row_layout = row_item.layout()
            
            if row_layout:
                checkbox = row_layout.itemAt(0).widget()
                label = row_layout.itemAt(1).widget()
                
                if checkbox and label and checkbox.isChecked():
                    selected_materials.append(label.text())
                    
        return selected_materials


    def process_dblayer(self):
        """ process layer options """
        if not self.utils.check_mandatory_fields(FIELDS_MANDATORY):
            return False

        if self.parent.dlg.radioDistOblique_db.isChecked() and self.parent.dlg.anchorpoint_x1_db.value() >= self.parent.dlg.anchorpoint_x2_db.value():
            self.parent.dlg.messageBar.pushMessage(
                    f"Anchor point X2 has to be bigger than X1:", level=Qgis.Warning, duration=3
                )
            return False

        is_points = self.parent.dlg.radioPoints_db.isChecked() or self.parent.dlg.radioPointsBlocks_db.isChecked()
        if is_points and not self.utils.check_mandatory_fields(["symbology_db"]):
            return False

        canvas = self.parent.iface.mapCanvas()
        canvas.freeze(True)
        self.parent.spinner.start()
        self._pump_ui()

        try:
            self.workspace_path = self.get_workspace()
            if is_points:
                # points
                layer_type = 'UA'
                where_query = f" cod_tnivel = '{layer_type}'"

                selected_mats = self.get_selected_materials()
                if selected_mats:
                    formatted_mats = ", ".join([f"'{m}'" for m in selected_mats])
                    where_query += f" AND nom_cmateria NOT IN ({formatted_mats})"

                if self.parent.dlg.exclude_red_points_db.isChecked():
                    where_query += " AND bol_nivelok = true"

                if self.parent.dlg.exclude_duplicated_points_db.isChecked():
                    where_query += " AND bol_duplicado = false"

                if not self.import_dblayer(layer_type, where_query):
                    return False

            if self.parent.dlg.radioBlocks_db.isChecked() or self.parent.dlg.radioPointsBlocks_db.isChecked():
                # blocks
                layer_type = 'FO'
                where_query = f" cod_tnivel = '{layer_type}'"
                where_query += " AND nom_nivel LIKE '%bl' AND dib_pieza is not NULL "

                if not self.import_dblayer(layer_type, where_query):
                    return False

            # close dialog
            self.parent.dlg.messageBar.pushMessage("Sections created successfully.", level=Qgis.Success, duration=5)
            self.parent.dlg.close()

        finally:
            self.parent.spinner.stop()
            canvas.freeze(False)
            canvas.refresh()


    def import_dblayer(self, layer_type, where_query):
        """ import layers from database """

        if self.parent.dlg.radioDistOblique_db.isChecked() and self.get_angle() == False:
            return False

        group_name = False
        if self.parent.dlg.radioDistOblique_db.isChecked():
            if self.parent.dlg.radioPointsBlocks_db.isChecked():
                group_name = "points and blocks"
        else:
            where_query = self.limit_projection(where_query)

        self._pump_ui()

        # Make base layer and section layers
        if not self.create_baselayer(where_query, layer_type):
            return False

        if not self.parent.dlg.radioDistOblique_db.isChecked() or (self.parent.dlg.radioDistOblique_db.isChecked() and (self.parent.dlg.radioPoints_db.isChecked() or (self.parent.dlg.radioPointsBlocks_db.isChecked() and layer_type == 'UA'))):

            if not self.create_planta(where_query, layer_type, group_name):
                return False

        if self.parent.dlg.radioDistOblique_db.isChecked():
            self.create_oblique(layer_type, where_query, group_name)
            return True

        if self.parent.dlg.section_ew_db.isChecked():
            vlayer_ew = self.create_dblayer("EW", where_query, layer_type)
            if vlayer_ew:
                self.slice_layer_ortho("EW", vlayer_ew, layer_type)

        if self.parent.dlg.section_ns_db.isChecked():
            vlayer_ns = self.create_dblayer("NS", where_query, layer_type)
            if vlayer_ns:
                self.slice_layer_ortho("NS", vlayer_ns, layer_type)

        if self.parent.dlg.section_ew_inverted_db.isChecked():
            vlayer_ew_neg = self.create_dblayer("EW", where_query, layer_type)
            if vlayer_ew_neg:
                self.slice_layer_ortho("EW_NEG", vlayer_ew_neg, layer_type)

        if self.parent.dlg.section_ns_inverted_db.isChecked():
            vlayer_ns_neg = self.create_dblayer("NS", where_query, layer_type)
            if vlayer_ns_neg:
                self.slice_layer_ortho("NS_NEG", vlayer_ns_neg, layer_type)

        return True


    def create_oblique(self, layer_type, where_query, group_name):
        """Create oblique sections."""
        angle = self.get_angle()
        sec = "EW"
        if (angle > 45 and angle <= 135):
            sec = "NS"

        where_query = self.limit_projection_anchor(where_query)
        vlayer_planta = self.create_dblayer(sec, where_query, layer_type, "3d")
        if vlayer_planta:
            layer_group_name = group_name
            if group_name:
                layer_group_name = f"Selected {group_name}"
            sliced_layer = self.slice_layer_oblique(sec, vlayer_planta, layer_type, layer_group_name, False)

        vlayer_rotated = self.layer_rotate(sliced_layer)

        if self.parent.dlg.debug_rotation.isChecked():
            self.utils.save_layer_gpkg(vlayer_rotated, self.workspace_path)
            QgsProject.instance().addMapLayer(vlayer_rotated, group_name == False)
            if group_name:
                group = self.get_or_make_group(f"Rotated {group_name}")
                group.addLayer(vlayer_rotated)

        vlayer_rotated_2d = self.layer_3d_to_2d(vlayer_rotated, sec)
        if vlayer_rotated_2d:                
            if group_name:
                layer_group_name = f"Reprojected {group_name}"
            self.slice_layer_oblique(sec, vlayer_rotated_2d, layer_type, layer_group_name)

        return True


    def layer_rotate(self, layer):
        """
        Rotates a layer of points clockwise by `angle` (in degrees) around (origin_x, origin_y).
        """
        self._pump_ui()
        angle = self.get_angle()

        # define rotate origin
        origin_x = self.parent.dlg.anchorpoint_x1_db.value()
        origin_y = self.parent.dlg.anchorpoint_y1_db.value()
        if angle > 90:
            origin_x = self.parent.dlg.anchorpoint_x2_db.value()
            origin_y = self.parent.dlg.anchorpoint_y2_db.value()

        # define rotate angle
        if angle > 135:
            angle = 360-(180-angle)
        elif angle > 90:
            angle = angle-90
        elif angle > 45:
            angle = 360-(90-angle)

        params = {
            'INPUT': layer,
            'ANGLE': angle,
            'ANCHOR': f"{origin_x},{origin_y}",
            'OUTPUT': 'TEMPORARY_OUTPUT'
        }

        result = processing.run("native:rotatefeatures", params, feedback=self._make_feedback())
        self._pump_ui()
        layer_rotated = result['OUTPUT']
        layer_rotated.setName(f"{layer.name()}{EXT_ROTATED}")

        # self.parent.dlg.messageBar.pushMessage("Layer rotated.", level=Qgis.Success, duration=5)
        print("Layer rotated", layer_rotated.name(), angle, f"{origin_x},{origin_y}")

        return layer_rotated


    def layer_3d_to_2d(self, layer3d, section_type):
        """
        Converts a pointz layer into a point layer using x or y coord together with the z coord.
        """
        self._pump_ui()

        if section_type == 'EW':
            expr = "make_point(x($geometry), z($geometry))"
        elif section_type == 'NS':
            expr = "make_point(y($geometry), z($geometry))"
        else:
            raise ValueError(f"Invalid section_type={section_type}. Expected 'EW' or 'NS'.")
        result = processing.run(
            "native:geometrybyexpression",
            {
                "INPUT": layer3d,
                "OUTPUT_GEOMETRY": 2,
                "WITH_Z": False,
                "WITH_M": False,
                "EXPRESSION": expr,
                "OUTPUT": "memory:",
            }, 
            feedback=self._make_feedback()
        )

        self._pump_ui()

        layer2d = result["OUTPUT"]
        layer2d.setName(f"{layer3d.name()}")
        return layer2d


    def limit_projection(self, where_query):
        """ add limits to where query """

        xmin = self.parent.dlg.limit_xmin_db.value()
        xmax = self.parent.dlg.limit_xmax_db.value()
        ymin = self.parent.dlg.limit_ymin_db.value()
        ymax = self.parent.dlg.limit_ymax_db.value()
        
        if xmin != 0 and xmax != 0 and ymin != 0 and ymax != 0:
            where_query += f" AND {COORDX} >= {xmin} AND {COORDX} <= {xmax} AND {COORDY} >= {ymin} AND {COORDY} <= {ymax}"

        return where_query


    def limit_projection_anchor(self, where_query):
        """ add limits to where query """

        xmin = self.parent.dlg.anchorpoint_x1_db.value()
        xmax = self.parent.dlg.anchorpoint_x2_db.value()
        
        if xmin != 0 and xmax != 0:
            where_query += f" AND {COORDX} >= {xmin} AND {COORDX} <= {xmax}"

        return where_query


    def create_baselayer(self, where_query, layer_type):
        """ load database layer as memory layer and return whole query """

        # 1. Get values from UI
        db_key = self.parent.dlg.sections_db.currentData()["value"]
        db_config = self.databases[db_key]
        db_name = db_config["db"]
        base_layer_name = f"{TABLE_NAME}_{layer_type}"

        self._pump_ui()
        
        # 2. Build a robust OGR connection string for MySQL
        ogr_uri = (
            f"MySQL:{db_name},host={db_config['host']},port={db_config['port']},"
            f"user={db_config['user']},password={db_config['passwd']},tables={TABLE_NAME}"
            f"|layername={TABLE_NAME}"
        )
        
        # 3. Use the OGR provider directly (highly stable on Windows)
        base_layer = QgsVectorLayer(ogr_uri, base_layer_name, "ogr")
        
        # Fallback to native MySQL provider if OGR fails (rare)
        if not base_layer.isValid():
            uri = QgsDataSourceUri()
            uri.setConnection(db_config['host'], str(db_config['port']), db_config['db'], db_config['user'], db_config['passwd'])
            uri.setDataSource("", TABLE_NAME, "")
            
            base_layer = QgsVectorLayer(uri.uri(), base_layer_name, "mysql")
            
            if not base_layer.isValid():
                self.parent.dlg.messageBar.pushMessage(f"Failed to connect to base table or view '{TABLE_NAME}' on {ogr_uri}.", level=Qgis.Critical, duration=5)
                return False

        self._pump_ui()
        success = base_layer.setSubsetString(where_query)
        
        if not success:
            self.parent.dlg.messageBar.pushMessage(f"Could not apply provider filter to {TABLE_NAME}.", level=Qgis.Warning, duration=5)

        if not base_layer.hasFeatures():
            self.parent.dlg.messageBar.pushMessage(f"No features in base layer loaded from {TABLE_NAME}. Maybe problems with your MySQL database?", level=Qgis.Warning, duration=5)
            return False

        QgsProject.instance().addMapLayer(base_layer, False)
        self._pump_ui()

        return True


    def create_planta(self, where_query, layer_type, group_name=False):
        """ create planta with all points and x/y projection """

        self._pump_ui()
        coords = f"{COORDX}, {COORDY}, {COORDZ}"

        points_layer_query = f"""
            SELECT *, make_point({coords}) AS geometry 
            FROM "{TABLE_NAME}_{layer_type}" 
            WHERE {where_query};
        """

        query_encoded = urllib.parse.quote(points_layer_query)
        points_layer_uri = f"?crs=epsg:25831&query={query_encoded}"

        xmin = int(self.parent.dlg.limit_xmin_db.value())
        xmax = int(self.parent.dlg.limit_xmax_db.value())
        ymin = int(self.parent.dlg.limit_ymin_db.value())
        ymax = int(self.parent.dlg.limit_ymax_db.value())
        points_layer_name = f"Planta_{layer_type}_{xmin}_{xmax}_{ymin}_{ymax}"
        points_layer = QgsVectorLayer(points_layer_uri, points_layer_name, "virtual")
        points_layer.setCrs(QgsCoordinateReferenceSystem("EPSG:25831"))

        if not points_layer.isValid():
            self.parent.dlg.messageBar.pushMessage("Failed to create virtual layer for Planta.", level=Qgis.Critical, duration=5)
            return False

        self._pump_ui()
        self.utils.save_layer_gpkg(points_layer, self.workspace_path)
        self._pump_ui()

        if group_name:
            group_name = f"Selected {group_name}"

        if layer_type == 'UA':
            self.apply_symbology(points_layer, self.workspace_path)
            QgsProject.instance().addMapLayer(points_layer, group_name == False)
            if group_name:
                group = self.get_or_make_group(group_name)
                group.addLayer(points_layer)
            self.parent.iface.setActiveLayer(points_layer)
        elif layer_type == 'FO':
            blocks2d_layer = QgsVectorLayer(points_layer_uri, f"Planta {layer_type}", "virtual")
            blocks2d_layer.setCrs(QgsCoordinateReferenceSystem("EPSG:25831"))
            blocks_layer = self.get_blocks(points_layer, self.workspace_path)
            if blocks_layer:
                self.utils_3d.create_polygon_3d(blocks_layer, points_layer, self.workspace_path, group_name)
                self.parent.iface.setActiveLayer(blocks_layer)

        self.parent.iface.zoomToActiveLayer()
        self._pump_ui()

        # self.parent.dlg.messageBar.pushMessage("Planta created successfully.", level=Qgis.Success, duration=5)
        print("Planta created", points_layer.name())

        return True


    def get_folder_name(self, layer, section_type, layer_type, name):
        """ build folder name """

        cave = self.parent.dlg.sections_db.currentData()["value"]
        thickness = int(self.parent.dlg.sections_thickness_db.value())
        folder_name = f"{name}_{cave}_{thickness}_{section_type}"

        min_val, max_val, field_name = self.get_min_max_val(layer, section_type)
        folder_name += f"_{int(min_val)}_{int(max_val)}_{layer_type}"

        return folder_name


    def get_min_max_val(self, layer, section_type):
        """ return field min and max values """

        if section_type == 'EW':
            field_name = COORDY
        elif section_type == 'NS':
            field_name = COORDX
        elif section_type == 'EW_NEG':
            field_name = COORDY_NEG
        elif section_type == 'NS_NEG':
            field_name = COORDX_NEG
        else:
            return 0, 0, ""

        idx = layer.fields().indexOf(field_name)
        if idx == -1:
            print(f"Error: Field '{field_name}' not found.")
            return False

        min_val = int(layer.minimumValue(idx))
        max_val = int(layer.maximumValue(idx))

        return min_val, max_val, field_name


    def create_dblayer(self, section_type, where_query, layer_type, geom_type="2d"):
        """ create virtual layer using the hidden base layer and add to project """

        self._pump_ui()

        if geom_type == '3d':
            coords = f"{COORDX}, {COORDY}, {COORDZ}"

            if layer_type == 'UA':
                layer_type_name = "Pnt"
            elif layer_type == 'FO':
                layer_type_name = "Bl"

        elif layer_type == 'UA':
            if section_type == 'EW':
                coord1 = COORDX
            elif section_type == 'NS':
                coord1 = COORDY
            elif section_type == 'EW_NEG':
                coord1 = COORDX_NEG
            elif section_type == 'NS_NEG':
                coord1 = COORDY_NEG

            coords = f"{coord1}, {COORDZ}"
            layer_type_name = "Pnt"

        elif layer_type == 'FO':
            if section_type == 'EW':
                coord1 = COORDX
            elif section_type == 'NS':
                coord1 = COORDY

            coords = f"{coord1}, {COORDZ}"
            layer_type_name = "Bl"

        vlayer_query = f"""
            SELECT *, make_point({coords}) AS geometry 
            FROM "{TABLE_NAME}_{layer_type}" 
            WHERE {where_query};
        """

        # Create Virtual Layer
        query_encoded = urllib.parse.quote(vlayer_query)
        vlayer_uri = f"?crs=epsg:25831&query={query_encoded}"

        vlayer = QgsVectorLayer(vlayer_uri, f"{TABLE_NAME}_{section_type}_{layer_type_name}", "virtual")
        vlayer.setCrs(QgsCoordinateReferenceSystem("EPSG:25831"))

        # Validate
        if not vlayer.isValid():
            self.parent.dlg.messageBar.pushMessage(f"Failed to create virtual layer for {TABLE_NAME}.", level=Qgis.Critical, duration=5)
            return False

        self._pump_ui()
        return vlayer


    def slice_layer_ortho(self, section_type, layer, layer_type):
        """
        Slices a QgsVectorLayer into multiple memory layers based on a X- or Y-coordinate field.
        """

        step = self.parent.dlg.sections_thickness_db.value()
        min_val, max_val, coord_field = self.get_min_max_val(layer, section_type)

        if layer_type == 'UA':
            layer_type_name = "Pnt"
        elif layer_type == 'FO':
            layer_type_name = "Bl"
        else:
            layer_type_name = ""

        # Create or find the group in the layer tree
        group_name = f"{section_type} cross-sections"
        group = self.get_or_make_group(group_name)
        folder_name = self.get_folder_name(layer, section_type, layer_type_name, "Ortho")

        # Get the geometry type and CRS for the memory layer creation
        wkb_type = QgsWkbTypes.displayString(layer.wkbType()).replace(" ", "")
        crs_authid = layer.crs().authid()

        # 2. Loop by ranges divided by thickness
        current_val = math.floor(min_val / step) * step

        while current_val <= max_val:
            self._pump_ui()
            next_val = current_val + step

            # Use an expression to filter features within the current slot
            expr = f'"{coord_field}" >= {current_val} AND "{coord_field}" < {next_val}'
            request = QgsFeatureRequest().setFilterExpression(expr)
            
            # Extract the features that match the slot
            features = list(layer.getFeatures(request))
            self._pump_ui()

            # 3. Save the vector layers in memory (only if the slot has features)
            if features:

                sec_group_name = f"{section_type}_{int(current_val)}_{int(next_val)}"
                sec_group = self.get_or_make_group(f"Sec_{sec_group_name}", group)

                layer_name = f"{layer_type_name}_{sec_group_name}"
                points_layer_uri = f"{wkb_type}?crs={crs_authid}"
                
                points_layer = QgsVectorLayer(points_layer_uri, layer_name, "memory")
                points_layer_data = points_layer.dataProvider()

                points_layer_data.addAttributes(layer.fields())
                points_layer.updateFields()

                points_layer_data.addFeatures(features)
                points_layer.updateExtents()

                slice_save_path = os.path.join(self.workspace_path, folder_name)
                self.utils.save_layer_gpkg(points_layer, slice_save_path)
                self._pump_ui()

                # 3. Save points and/or blocks layers to file
                if layer_type == 'UA':
                    QgsProject.instance().addMapLayer(points_layer, False)
                    sec_group.addLayer(points_layer)
                    self.apply_symbology(points_layer, slice_save_path, sec_group)

                elif layer_type == 'FO':
                    self.create_blocks(points_layer, slice_save_path, sec_group)

            current_val = next_val
            
        self.parent.dlg.messageBar.pushMessage(f"Successfully sliced {section_type} into slots of {step}.", level=Qgis.Success, duration=5)


    def get_or_make_group(self, group_name, parent=QgsProject.instance().layerTreeRoot()):
        """ get group from layer tree or create new if it doesn't exist """

        group = parent.findGroup(group_name)
        if not group:
            group = parent.insertGroup(0, group_name)
            group.setExpanded(False)

        return group


    def apply_symbology(self, layer, path, group=False):
        """ filter active layer by query """

        self.set_symbology(layer)

        # save style to gpkg
        symbology = self.parent.dlg.symbology_db.currentText()
        symbology_name = symbology.split(".qml")[0]
        layer.saveStyleToDatabase(symbology_name, "", True, "")

        if group and self.parent.dlg.filter_expr_db.text() != "" and self.parent.dlg.symbology_overlay_db.currentText() != COMBO_SELECT:
            self.make_overlay(layer, path, group)


    def make_overlay(self, layer, path, group):
        """ duplicate existing layer in layer group """

        print("make overlay for layer", layer.name())
        self._pump_ui()

        layer_clone = QgsVectorLayer(layer.source(), layer.name() + "_overlay")
        layer_clone.setName(layer.name() + "_overlay")
        self.utils.save_layer_gpkg(layer_clone, path, False)

        layer_final = self.remove_filtered_features(layer_clone.name(), True, self.parent.dlg.filter_expr_db.text(), path)

        if layer_final.hasFeatures():
            QgsProject.instance().addMapLayer(layer_final, False)
            group.addLayer(layer_final)

            # save style to gpkg
            self.set_symbology(layer_final, True)
            symbology = self.parent.dlg.symbology_overlay_db.currentText()
            symbology_name = symbology.split(".qml")[0]
            layer_final.saveStyleToDatabase(symbology_name, "", True, "")


    def remove_filtered_features(self, layer_name, overlay, filter_text, path):
        """ remove all features from vector layer which are filtered out """

        layer = QgsVectorLayer(path + f"/{layer_name}.gpkg|layername={layer_name}", layer_name)

        symbology = self.parent.dlg.symbology_db.currentText()
        if overlay:
            filter_text = self.parent.dlg.filter_expr_db.text()
            symbology = self.parent.dlg.symbology_overlay_db.currentText()

        if filter_text == "" or symbology == COMBO_SELECT:
            print("no filter to apply, so nothing to delete")
            return layer

        inverse_expression = f'NOT ({filter_text})'
        request = QgsFeatureRequest(QgsExpression(inverse_expression))
        ids_to_delete = [f.id() for f in layer.getFeatures(request)]

        if ids_to_delete:
            layer.startEditing()
            layer.deleteFeatures(ids_to_delete)

        if not layer.commitChanges():
            print("Failed to commit changes:", layer.name(), layer.commitErrors())

        layer.setSubsetString("")

        return layer


    def set_symbology(self, layer, overlay=False):
        """ set symbology from selected qml file """

        symbology = self.parent.dlg.symbology_db.currentText()
        if overlay:
            symbology = self.parent.dlg.symbology_overlay_db.currentText()

        symbology_path = os.path.join(self.parent.utils.get_path_qml(), symbology)
        layer.loadNamedStyle(symbology_path)
        layer.triggerRepaint()


    def set_symbology_simple(self, layer):
        """ set symbology from selected qml file """

        symbology_path = os.path.join(self.parent.utils.get_path_qml(), "structures_db_simple.qml")
        layer.loadNamedStyle(symbology_path)
        layer.triggerRepaint()
        

    def get_blocks(self, layer, path, group=QgsProject.instance().layerTreeRoot()):
        """ get blocks from point layer """

        self._pump_ui()

        params = {
            'INPUT': layer.source(),
            'FIELD': 'dib_pieza',
            'TYPE': 3,
            'OUTPUT': 'TEMPORARY_OUTPUT'
        }

        result = processing.run("qgis:minimumboundinggeometry", params, feedback=self._make_feedback())
        self._pump_ui()

        if not result['OUTPUT'].hasFeatures():
            return

        result['OUTPUT'].setName(f"{layer.name()}_bl")

        return result['OUTPUT']


    def create_blocks(self, layer, path, group=QgsProject.instance().layerTreeRoot()):
        """ create blocks from point layer """

        self._pump_ui()

        # paint polygons as points
        if self.parent.dlg.option_points_db.isChecked():
            QgsProject.instance().addMapLayer(layer, False)
            group.addLayer(layer)
            return

        # apply geoprocess convex hull
        params = {
            'INPUT': layer.source(),
            'FIELD': 'dib_pieza',
            'TYPE': 3,
            'OUTPUT': 'TEMPORARY_OUTPUT'
        }

        result = processing.run("qgis:minimumboundinggeometry", params, feedback=self._make_feedback())
        self._pump_ui()

        if not result['OUTPUT'].hasFeatures():
            return

        QgsProject.instance().addMapLayer(result['OUTPUT'], False)
        group.addChildNode(QgsLayerTreeLayer(result['OUTPUT']))
        result['OUTPUT'].setName(f"{layer.name()}_bl")

        # apply style
        symbology_path = os.path.join(self.parent.utils.get_path_qml(), "blocks.qml")
        result['OUTPUT'].loadNamedStyle(symbology_path)
        result['OUTPUT'].triggerRepaint()

        self.utils.save_layer_gpkg(result['OUTPUT'], path)
        self._pump_ui()

        return result['OUTPUT']


    def is_angle(self):
        """ Is angle filled """

        return self.parent.dlg.anchorpoint_angle_db.value() != 0


    def is_anchor_points(self):
        """ Is anchor_points filled? """

        return self.parent.dlg.anchorpoint_x1_db.value() != 0 and self.parent.dlg.anchorpoint_x2_db.value() != 0 and self.parent.dlg.anchorpoint_y1_db.value() != 0 and self.parent.dlg.anchorpoint_y2_db.value() != 0


    def get_angle(self):
        """ Get angle from anchor points or angle field """
        if not self.is_anchor_points():
            self.parent.dlg.messageBar.pushMessage("You must specify anchor points.", level=Qgis.Critical, duration=3)
            return False

        angle = self.parent.dlg.anchorpoint_angle_db.value()
        return angle


    def calc_angle(self, P1, P2): 
        """ Given two points as lists, calculate the angle of vector P1-P2 repect horizontal clockwise. """

        V = [P2[0]-P1[0], P2[1]-P1[1]]
        if V[0] < 0 and V[1] < 0 or V[0] > 0 and V[1] < 0:
            V = [V[0]*(-1), V[1]*(-1)]
        
        return math.degrees(math.acos(V[0]/(math.sqrt(V[0]**2 + V[1]**2))))


    def set_angle(self):
        """Set field angle with value calculated from points."""
        x1 = self.parent.dlg.anchorpoint_x1_db.value()
        y1 = self.parent.dlg.anchorpoint_y1_db.value()
        x2 = self.parent.dlg.anchorpoint_x2_db.value()
        y2 = self.parent.dlg.anchorpoint_y2_db.value()

        if x1 == x2 and y1 == y2:
            return

        self.parent.dlg.anchorpoint_angle_db.setValue(self.calc_angle([x1, y1], [x2, y2]))


    def reset_anchorpoint2(self):
        """Reset point fields."""
        self.parent.dlg.anchorpoint_x2_db.clear()
        self.parent.dlg.anchorpoint_y2_db.clear()


    def slice_layer_oblique(self, section_type, layer, layer_type, group_name=False, apply_symbology=True):
        """Creates a single slice as memory layer based on an oblique baseline."""
        if not self.is_anchor_points():
            self.parent.dlg.messageBar.pushMessage("You must specify anchor points.", level=Qgis.Critical, duration=3)
            return

        x1 = self.parent.dlg.anchorpoint_x1_db.value()
        y1 = self.parent.dlg.anchorpoint_y1_db.value()
        x2 = self.parent.dlg.anchorpoint_x2_db.value()
        y2 = self.parent.dlg.anchorpoint_y2_db.value()

        step = self.parent.dlg.sections_thickness_db.value()
        angle_deg = self.get_angle()
        angle_rad = math.radians(angle_deg)
        cos_a = math.cos(angle_rad)
        sin_a = math.sin(angle_rad)

        # Keep the +Y ("above the red line") side positive for both upward and downward slopes
        if cos_a < 0:
            sin_a = -sin_a
            cos_a = -cos_a

        if layer_type == 'UA':
            layer_type_name = "Pnt"
        elif layer_type == 'FO':
            layer_type_name = "Bl"
        else:
            layer_type_name = ""

        folder_name = self.get_folder_name(layer, section_type, layer_type, "Oblique")
        wkb_type = QgsWkbTypes.displayString(layer.wkbType()).replace(" ", "")
        crs_authid = layer.crs().authid()

        self._pump_ui()

        perp_expr = f"(-(\"{COORDX}\" - {x1}) * {sin_a} + (\"{COORDY}\" - {y1}) * {cos_a})"
        expr = f"{perp_expr} >= 0 AND {perp_expr} < {step}"
        
        request = QgsFeatureRequest().setFilterExpression(expr)
        features = list(layer.getFeatures(request))
        self._pump_ui()

        if not features:
            return None

        name = f"{layer_type_name}_oblicua"
        if apply_symbology:
            name = "Azdo_oblicua"
        layer_name = f"{name}_{int(step)}_from_X{int(x1)}_Y{int(y1)}"
        if self.is_anchor_points():
            layer_name += f"_to_X{int(x2)}_Y{int(y2)}"

        if layer.name().endswith(EXT_ROTATED):
            layer_name += EXT_ROTATED

        uri = f"{wkb_type}?crs={crs_authid}"
        mem_layer = QgsVectorLayer(uri, layer_name, "memory")
        mem_layer_data = mem_layer.dataProvider()

        mem_layer_data.addAttributes(layer.fields())
        mem_layer.updateFields()

        mem_layer_data.addFeatures(features)
        mem_layer.updateExtents()

        slice_save_path = os.path.join(self.workspace_path, folder_name)
        self.utils.save_layer_gpkg(mem_layer, slice_save_path)
        self._pump_ui()

        if layer_type == 'UA':
            QgsProject.instance().addMapLayer(mem_layer, group_name==False)
            if group_name:
                group = self.get_or_make_group(group_name)
                group.addChildNode(QgsLayerTreeLayer(mem_layer))

            if apply_symbology:
                self.apply_symbology(mem_layer, slice_save_path)
            else:
                self.set_symbology_simple(mem_layer)
        elif layer_type == 'FO':
            blocks_layer = self.get_blocks(mem_layer, slice_save_path)
            if blocks_layer:
                if apply_symbology:
                    group = QgsProject.instance().layerTreeRoot()
                    if group_name:
                        group = self.get_or_make_group(group_name)
                    self.create_blocks(mem_layer, slice_save_path, group)
                else:
                    self.utils_3d.create_polygon_3d(blocks_layer, mem_layer, slice_save_path, group_name)

        # self.parent.dlg.messageBar.pushMessage("Oblique section created successfully.", level=Qgis.Success, duration=5)
        print("Oblique section created", mem_layer.name())

        return mem_layer