"""
Build ONE minimal TCK JDBC test job to verify the tacokit format opens in Studio:

    JDBCConnection (sqlite) --OnSubjobOk--> JDBCInput (select * from Album) --row1--> tLogRow

This is a format-verification spike (no house wrapper) before integrating the TCK
writer into the main generator. Generates + deploys TCK_JDBC_Test; open it in
Studio and confirm it loads WITHOUT the "String -> ComponentProperties" error.

  python scripts/make_tck_jdbc_test.py
"""

import framework_paths as fp
import talend_job_builder as tjb
import tck_jdbc

JOB = "TCK_JDBC_Test"
VERSION = "0.1"

# SQLite Chinook via JDBC (driver jar resolved from .m2 as an mvn coordinate).
JDBC_URL = (
    "jdbc:sqlite:C:/Users/sbondalakumnta/AppData/Roaming/DBeaverData/"
    "workspace6/.metadata/sample-database-sqlite-1/Chinook.db"
)
JDBC_CLASS = "org.sqlite.JDBC"
JAR_MVN = "mvn:org.xerial/sqlite-jdbc/3.44.1.0/jar"

ALBUM_COLS = [
    {"name": "AlbumId", "type": "id_Integer", "key": True, "length": -1, "nullable": False},
    {"name": "Title", "type": "id_String", "length": 160, "nullable": False},
    {"name": "ArtistId", "type": "id_Integer", "length": -1, "nullable": False},
]


def main():
    catalog = tjb.load_catalog(fp.CATALOG)
    conn_name, input_name, log_name = "tDBConnection_1", "tDBInput_1", "tLogRow_1"

    conn_node = tck_jdbc.build_jdbc_connection_node(conn_name, JDBC_URL, JDBC_CLASS, JAR_MVN, pos=(256, 112))
    input_node = tck_jdbc.build_jdbc_input_node(
        input_name, conn_name, '"select * from Album"', ALBUM_COLS, pos=(448, 256)
    )
    log_node = tjb.build_node(
        {"type": "tLogRow", "name": log_name, "settings": {}},
        catalog,
        idx=2,
        schema=ALBUM_COLS,
        role="TARGET",
        pos=(704, 256),
    )

    row = tjb.flow_connection(input_name, log_name, "row1", ALBUM_COLS)
    # OnSubjobOk trigger matching a real working job (lineStyle 1, outputId 1).
    trig = (
        f'  <connection connectorName="SUBJOB_OK" label="OnSubjobOk" lineStyle="1"'
        f' metaname="{conn_name}" offsetLabelX="0" offsetLabelY="0" outputId="1"'
        f' source="{conn_name}" target="{input_name}">\n'
        f'    <elementParameter field="TEXT" name="UNIQUE_NAME" value="OnSubjobOk1" show="false"/>\n'
        f"  </connection>"
    )

    header = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<talendfile:ProcessType xmi:version="2.0" xmlns:xmi="http://www.omg.org/XMI"'
        ' xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'
        ' xmlns:TalendMapper="http://www.talend.org/mapper"'
        ' xmlns:talendfile="platform:/resource/org.talend.model/model/TalendFile.xsd"'
        ' defaultContext="Default" jobType="Standard">'
    )
    parts = [
        header,
        tjb.context_block([]),
        tjb.JOB_PARAMETERS,
        conn_node,
        input_node,
        log_node,
        trig,
        row,
        tjb.subjob_block(conn_name),
        tjb.subjob_block(input_name),
        "</talendfile:ProcessType>",
    ]
    item = "\n".join(parts) + "\n"

    # .properties (with the project author link so Studio can open/rename it).
    spec = {"job_name": JOB, "version": VERSION}
    id_factory = tjb.IdFactory(f"{JOB}|{VERSION}", taken=tjb.scan_existing_ids(fp.WORKSPACE_PROCESS))
    project_meta = tjb.detect_project_meta(fp.WORKSPACE_PROCESS)
    props = tjb.build_properties(spec, id_factory, project_meta)

    problems = tjb.validate_item_structure(item)
    if problems:
        print("STRUCTURE PROBLEMS:", problems)

    out = fp.OUTPUT_DIR
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{JOB}_{VERSION}.item").write_text(item, encoding="utf-8")
    (out / f"{JOB}_{VERSION}.properties").write_text(props, encoding="utf-8")
    print(f"Wrote {JOB}_{VERSION}.item / .properties  (structure {'OK' if not problems else 'CHECK'})")
    print("Next: python scripts/deploy_jobs.py TCK_JDBC_Test --allow-collision")


if __name__ == "__main__":
    main()
