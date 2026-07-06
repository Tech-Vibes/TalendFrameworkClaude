"""
TCK (tacokit) JDBC node writer.

Talend's modern JDBC components (componentName "JDBCConnection" / "JDBCInput")
are NOT classic Javajet — Studio stores their config as `configuration.*`
property paths under a fixed TACOKIT_COMPONENT_ID, and loads them into a
ComponentProperties object. A classic elementParameter .item makes Studio throw
"String cannot be cast to ComponentProperties".

These node builders reproduce the EXACT shape harvested from a real, working
Studio job (V_FileLoad_to_S3), substituting only the connection/query/schema and
keeping every other parameter verbatim so the node deserializes cleanly.

Driver jar: given as an mvn coordinate (mvn:group/artifact/version/jar) resolved
from Talend's .m2 — e.g. mvn:org.xerial/sqlite-jdbc/3.44.1.0/jar.
"""

# Fixed tacokit component ids (base64 of "newjdbc#JDBC#Input" etc.), copied verbatim.
TACOKIT_ID_INPUT = "bmV3amRiYyNKREJDI0lucHV0"
TACOKIT_ID_CONNECTION = "bmV3amRiYyNKREJDI0lucHV0Connection"
TACOKIT_ID_OUTPUT = "bmV3amRiYyNKREJDI091dHB1dA"  # newjdbc#JDBC#Output

# Extra metadata connectors every JDBC node carries (besides the FLOW schema).
_AUX_METADATA = """    <metadata connector="LOOKUP" name="LOOKUP"/>
    <metadata connector="MERGE" name="MERGE"/>
    <metadata connector="REJECT" name="REJECT">
      <column comment="" defaultValue="" key="false" length="255" name="errorCode" nullable="false" pattern="" precision="-1" sourceType="" type="id_String" originalLength="-1" usefulColumn="true"/>
      <column comment="" defaultValue="" key="false" length="255" name="errorMessage" nullable="false" pattern="" precision="-1" sourceType="" type="id_String" originalLength="-1" usefulColumn="true"/>
    </metadata>"""


def _esc(v):
    return str(v).replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")


def _column_xml(col):
    return (
        f'      <column comment="" defaultValue="" key="{str(col.get("key", False)).lower()}"'
        f' length="{col.get("length", -1)}" name="{_esc(col["name"])}"'
        f' nullable="{str(col.get("nullable", True)).lower()}" pattern=""'
        f' precision="{col.get("precision", -1)}" sourceType=""'
        f' type="{col.get("type", "id_String")}" originalLength="-1" usefulColumn="true"/>'
    )


def build_jdbc_connection_node(unique, jdbc_url, jdbc_class, jar_mvn, user="", password="", pos=(256, 96)):
    """A JDBCConnection (tacokit) node holding the datastore (url/class/jar/creds).

    user/password are emitted ONLY when provided — a credential-less DB (e.g.
    SQLite) omits them entirely, matching how Studio writes a working node.
    """
    x, y = pos
    jar_rows = (
        f'      <elementValue elementRef="configuration.jdbcDriver[].path" value="{_esc(jar_mvn)}" id="0"/>\n'
        if jar_mvn
        else ""
    )
    creds = ""
    if user:
        creds += f'    <elementParameter field="TEXT" name="configuration.userId" value="{_esc(user)}"/>\n'
    if password:
        creds += f'    <elementParameter field="PASSWORD" name="configuration.password" value="{_esc(password)}"/>\n'
    return f'''  <node componentName="JDBCConnection" componentVersion="2" offsetLabelX="0" offsetLabelY="0" posX="{x}" posY="{y}">
    <elementParameter field="TEXT" name="UNIQUE_NAME" value="{unique}" show="false"/>
    <elementParameter field="TECHNICAL" name="TACOKIT_COMPONENT_ID" value="{TACOKIT_ID_CONNECTION}" show="false"/>
    <elementParameter field="QUERYSTORE_TYPE" name="QUERYSTORE" value="" show="false"/>
    <elementParameter field="TECHNICAL" name="QUERYSTORE:REPOSITORY_QUERYSTORE_TYPE" value="" show="false"/>
    <elementParameter field="TECHNICAL" name="QUERYSTORE:QUERYSTORE_TYPE" value="BUILT_IN"/>
    <elementParameter field="CHECK" name="configuration.enableDBType" value="false" show="false"/>
    <elementParameter field="CHECK" name="configuration.setRawUrl" value="true" show="false"/>
    <elementParameter field="TEXT" name="configuration.jdbcUrl" value="{_esc(jdbc_url)}"/>
    <elementParameter field="TEXT" name="configuration.port" value="80" show="false"/>
    <elementParameter field="TABLE" name="configuration.parameters" show="false"/>
    <elementParameter field="TABLE" name="configuration.jdbcDriver">
{jar_rows}    </elementParameter>
    <elementParameter field="TACOKIT_VALUE_SELECTION" name="configuration.jdbcClass" value="{_esc(jdbc_class)}"/>
{creds}    <elementParameter field="CHECK" name="configuration.useSharedDBConnection" value="false"/>
    <elementParameter field="CHECK" name="configuration.useDataSource" value="false"/>
    <elementParameter field="MAPPING_TYPE" name="configuration.dbMapping" value="mysql_id" show="false"/>
    <elementParameter field="CLOSED_LIST" name="configuration.snowflakeAuth.authenticationType" value="BASIC" show="false"/>
    <elementParameter field="CLOSED_LIST" name="configuration.snowflakeAuth.grantType" value="CLIENT_CREDENTIALS" show="false"/>
    <elementParameter field="CHECK" name="configuration.useAutoCommit" value="true"/>
    <elementParameter field="CHECK" name="configuration.autoCommit" value="false"/>
    <elementParameter field="CHECK" name="configuration.defineProtocol" value="false" show="false"/>
    <elementParameter field="TEXT" name="configuration.connectionTimeOut" value="30" show="false"/>
    <elementParameter field="TEXT" name="configuration.connectionValidationTimeOut" value="10" show="false"/>
    <elementParameter field="TECHNICAL" name="configuration.__version" value="-1" show="false"/>
    <metadata connector="FLOW" name="{unique}"/>
{_AUX_METADATA}
  </node>'''


def jar_to_mvn(jar_path):
    """Derive an mvn coordinate from a Maven (.m2) jar path, or None.

    .../repository/org/xerial/sqlite-jdbc/3.44.1.0/sqlite-jdbc-3.44.1.0.jar
      -> mvn:org.xerial/sqlite-jdbc/3.44.1.0/jar
    """
    p = str(jar_path).replace("\\", "/")
    if "/repository/" not in p:
        return None
    parts = p.split("/repository/", 1)[1].split("/")
    if len(parts) < 4:
        return None
    version, artifact, group = parts[-2], parts[-3], ".".join(parts[:-3])
    return f"mvn:{group}/{artifact}/{version}/jar"


def build_jdbc_input_node(unique, connection_unique, query, columns, pos=(448, 96)):
    """A JDBCInput (tacokit) node that reads via an existing JDBCConnection."""
    x, y = pos
    cols = "\n".join(_column_xml(c) for c in columns)
    return f'''  <node componentName="JDBCInput" componentVersion="2" offsetLabelX="0" offsetLabelY="0" posX="{x}" posY="{y}">
    <elementParameter field="TEXT" name="UNIQUE_NAME" value="{unique}" show="false"/>
    <elementParameter field="TECHNICAL" name="TACOKIT_COMPONENT_ID" value="{TACOKIT_ID_INPUT}" show="false"/>
    <elementParameter field="QUERYSTORE_TYPE" name="QUERYSTORE" value="" show="false"/>
    <elementParameter field="TECHNICAL" name="QUERYSTORE:REPOSITORY_QUERYSTORE_TYPE" value="" show="false"/>
    <elementParameter field="TECHNICAL" name="QUERYSTORE:QUERYSTORE_TYPE" value="BUILT_IN"/>
    <elementParameter field="CHECK" name="configuration.dataSet.dataStore.enableDBType" value="false" show="false"/>
    <elementParameter field="CHECK" name="configuration.dataSet.dataStore.setRawUrl" value="true" show="false"/>
    <elementParameter field="TEXT" name="configuration.dataSet.dataStore.jdbcUrl" value="jdbc:" show="false"/>
    <elementParameter field="TEXT" name="configuration.dataSet.dataStore.port" value="80" show="false"/>
    <elementParameter field="TABLE" name="configuration.dataSet.dataStore.parameters" show="false"/>
    <elementParameter field="TABLE" name="configuration.dataSet.dataStore.jdbcDriver" show="false"/>
    <elementParameter field="CHECK" name="configuration.dataSet.dataStore.useSharedDBConnection" value="false" show="false"/>
    <elementParameter field="CHECK" name="configuration.dataSet.dataStore.useDataSource" value="false" show="false"/>
    <elementParameter field="MAPPING_TYPE" name="configuration.dataSet.dataStore.dbMapping" value="mysql_id" show="false"/>
    <elementParameter field="CLOSED_LIST" name="configuration.dataSet.dataStore.snowflakeAuth.authenticationType" value="BASIC" show="false"/>
    <elementParameter field="CLOSED_LIST" name="configuration.dataSet.dataStore.snowflakeAuth.grantType" value="CLIENT_CREDENTIALS" show="false"/>
    <elementParameter field="MEMO_SQL" name="configuration.dataSet.sqlQuery" value="{_esc(query)}"/>
    <elementParameter field="CHECK" name="configuration.dataSet.dataStore.useAutoCommit" value="true" show="false"/>
    <elementParameter field="CHECK" name="configuration.dataSet.dataStore.autoCommit" value="false" show="false"/>
    <elementParameter field="CHECK" name="configuration.dataSet.dataStore.defineProtocol" value="false" show="false"/>
    <elementParameter field="TEXT" name="configuration.dataSet.dataStore.connectionTimeOut" value="30" show="false"/>
    <elementParameter field="TEXT" name="configuration.dataSet.dataStore.connectionValidationTimeOut" value="10" show="false"/>
    <elementParameter field="CHECK" name="configuration.config.useCursor" value="false"/>
    <elementParameter field="TEXT" name="configuration.config.cursorSize" value="1000" show="false"/>
    <elementParameter field="CHECK" name="configuration.config.trimAllStringOrCharColumns" value="false"/>
    <elementParameter field="TABLE" name="configuration.config.columnTrims" show="false"/>
    <elementParameter field="CHECK" name="configuration.config.enableMapping" value="false"/>
    <elementParameter field="CLOSED_LIST" name="configuration.config.mapping" value="MYSQL" show="false"/>
    <elementParameter field="CHECK" name="configuration.config.allowSpecialName" value="false"/>
    <elementParameter field="CHECK" name="configuration.config.usePreparedStatement" value="false"/>
    <elementParameter field="TABLE" name="configuration.config.preparedStatementParameters" show="false"/>
    <elementParameter field="CHECK" name="configuration.config.useQueryTimeout" value="false"/>
    <elementParameter field="TEXT" name="configuration.config.queryTimeout" value="30" show="false"/>
    <elementParameter field="CHECK" name="USE_EXISTING_CONNECTION" value="true"/>
    <elementParameter field="COMPONENT_LIST" name="CONNECTION" value="{connection_unique}"/>
    <elementParameter field="TECHNICAL" name="configuration.dataSet.__version" value="-1" show="false"/>
    <elementParameter field="TECHNICAL" name="configuration.dataSet.dataStore.__version" value="-1" show="false"/>
    <metadata connector="FLOW" name="{unique}">
{cols}
    </metadata>
{_AUX_METADATA}
  </node>'''


def build_jdbc_output_node(
    unique,
    connection_unique,
    table,
    columns,
    data_action="INSERT",
    create_if_not_exists=False,
    clear_data=False,
    pos=(704, 96),
):
    """A JDBCOutput (tacokit) node writing via an existing JDBCConnection.

    table = bare table name; data_action = INSERT|UPDATE|... ; create_if_not_exists
    issues a CREATE TABLE IF NOT EXISTS. Reproduces the exact shape Studio writes.
    """
    x, y = pos
    cols = "\n".join(_column_xml(c) for c in columns)
    reject_cols = cols + (
        '\n      <column comment="" defaultValue="" key="false" length="255" name="errorCode"'
        ' nullable="false" pattern="" precision="-1" sourceType="" type="id_String" originalLength="-1" usefulColumn="true"/>'
        '\n      <column comment="" defaultValue="" key="false" length="255" name="errorMessage"'
        ' nullable="false" pattern="" precision="-1" sourceType="" type="id_String" originalLength="-1" usefulColumn="true"/>'
    )
    return f'''  <node componentName="JDBCOutput" componentVersion="1" offsetLabelX="0" offsetLabelY="0" posX="{x}" posY="{y}">
    <elementParameter field="TEXT" name="UNIQUE_NAME" value="{unique}" show="false"/>
    <elementParameter field="TECHNICAL" name="TACOKIT_COMPONENT_ID" value="{TACOKIT_ID_OUTPUT}" show="false"/>
    <elementParameter field="QUERYSTORE_TYPE" name="QUERYSTORE" value="" show="false"/>
    <elementParameter field="TECHNICAL" name="QUERYSTORE:REPOSITORY_QUERYSTORE_TYPE" value="" show="false"/>
    <elementParameter field="TECHNICAL" name="QUERYSTORE:QUERYSTORE_TYPE" value="BUILT_IN"/>
    <elementParameter field="CHECK" name="configuration.dataSet.dataStore.enableDBType" value="false" show="false"/>
    <elementParameter field="CHECK" name="configuration.dataSet.dataStore.setRawUrl" value="true" show="false"/>
    <elementParameter field="TEXT" name="configuration.dataSet.dataStore.jdbcUrl" value="jdbc:" show="false"/>
    <elementParameter field="TEXT" name="configuration.dataSet.dataStore.port" value="80" show="false"/>
    <elementParameter field="TABLE" name="configuration.dataSet.dataStore.parameters" show="false"/>
    <elementParameter field="TABLE" name="configuration.dataSet.dataStore.jdbcDriver" show="false"/>
    <elementParameter field="CHECK" name="configuration.dataSet.dataStore.useSharedDBConnection" value="false" show="false"/>
    <elementParameter field="CHECK" name="configuration.dataSet.dataStore.useDataSource" value="false" show="false"/>
    <elementParameter field="MAPPING_TYPE" name="configuration.dataSet.dataStore.dbMapping" value="mysql_id" show="false"/>
    <elementParameter field="CLOSED_LIST" name="configuration.dataSet.dataStore.snowflakeAuth.authenticationType" value="BASIC" show="false"/>
    <elementParameter field="CLOSED_LIST" name="configuration.dataSet.dataStore.snowflakeAuth.grantType" value="CLIENT_CREDENTIALS" show="false"/>
    <elementParameter field="TACOKIT_VALUE_SELECTION" name="configuration.dataSet.tableName" value="&quot;{_esc(table)}&quot;"/>
    <elementParameter field="CLOSED_LIST" name="configuration.dataAction" value="{data_action}"/>
    <elementParameter field="CHECK" name="configuration.clearData" value="{str(clear_data).lower()}"/>
    <elementParameter field="CHECK" name="configuration.dieOnError" value="false"/>
    <elementParameter field="CHECK" name="configuration.createTableIfNotExists" value="{str(create_if_not_exists).lower()}" show="false"/>
    <elementParameter field="TEXT" name="configuration.varcharLength" value="-1" show="false"/>
    <elementParameter field="TABLE" name="configuration.keysForCreateTableAndDML.keys" show="false"/>
    <elementParameter field="TABLE" name="configuration.keysForDML.keys" show="false"/>
    <elementParameter field="CLOSED_LIST" name="configuration.sortStrategy" value="COMPOUND" show="false"/>
    <elementParameter field="TABLE" name="configuration.sortKeys" show="false"/>
    <elementParameter field="CLOSED_LIST" name="configuration.distributionStrategy" value="AUTO" show="false"/>
    <elementParameter field="TABLE" name="configuration.distributionKeys" show="false"/>
    <elementParameter field="TABLE" name="configuration.ignoreUpdate" show="false"/>
    <elementParameter field="CHECK" name="configuration.dataSet.dataStore.useAutoCommit" value="true" show="false"/>
    <elementParameter field="CHECK" name="configuration.dataSet.dataStore.autoCommit" value="false" show="false"/>
    <elementParameter field="CHECK" name="configuration.dataSet.dataStore.defineProtocol" value="false" show="false"/>
    <elementParameter field="TEXT" name="configuration.dataSet.dataStore.connectionTimeOut" value="30" show="false"/>
    <elementParameter field="TEXT" name="configuration.dataSet.dataStore.connectionValidationTimeOut" value="10" show="false"/>
    <elementParameter field="TEXT" name="configuration.commitEvery" value="10000"/>
    <elementParameter field="TABLE" name="configuration.additionalColumns"/>
    <elementParameter field="CHECK" name="configuration.useFieldOptions" value="false"/>
    <elementParameter field="TABLE" name="configuration.fieldOptions" show="false"/>
    <elementParameter field="CHECK" name="configuration.debugQuery" value="false"/>
    <elementParameter field="CHECK" name="configuration.useBatch" value="true"/>
    <elementParameter field="TEXT" name="configuration.batchSize" value="10000"/>
    <elementParameter field="CHECK" name="configuration.useQueryTimeout" value="false"/>
    <elementParameter field="TEXT" name="configuration.queryTimeout" value="30" show="false"/>
    <elementParameter field="CHECK" name="configuration.rewriteBatchedStatements" value="true" show="false"/>
    <elementParameter field="CHECK" name="configuration.useOriginColumnName" value="true" show="false"/>
    <elementParameter field="CHECK" name="USE_EXISTING_CONNECTION" value="true"/>
    <elementParameter field="COMPONENT_LIST" name="CONNECTION" value="{connection_unique}"/>
    <elementParameter field="TECHNICAL" name="configuration.dataSet.__version" value="-1" show="false"/>
    <elementParameter field="TECHNICAL" name="configuration.dataSet.dataStore.__version" value="-1" show="false"/>
    <metadata connector="FLOW" name="{unique}">
{cols}
    </metadata>
    <metadata connector="LOOKUP" name="LOOKUP"/>
    <metadata connector="MERGE" name="MERGE"/>
    <metadata connector="reject" name="reject">
{reject_cols}
    </metadata>
  </node>'''
