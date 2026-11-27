import uuid
import requests
from werkzeug.utils import secure_filename
import os
import re
from io import BytesIO
from flask import Flask, render_template, request, redirect, url_for, session, flash, send_file
from datetime import datetime, timedelta, timezone
from werkzeug.security import generate_password_hash, check_password_hash
from db import get_connection
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment
from reportlab.lib.pagesizes import letter, landscape
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib import colors

app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', 'clave_secreta_institucional_utcubamba_2026')
TZ_PERU = timezone(timedelta(hours=-5))

def ahora_peru():
    return datetime.now(TZ_PERU).replace(tzinfo=None)

def media_url(valor):
    if not valor:
        return ''
    if str(valor).startswith(('http://', 'https://')):
        return valor
    return url_for('static', filename='uploads/' + str(valor))

app.jinja_env.globals['media_url'] = media_url

def subir_archivo_nube(file_storage, carpeta):
    if not file_storage or not file_storage.filename:
        return None
    nombre_limpio = secure_filename(file_storage.filename)
    if not nombre_limpio:
        return None

    supabase_url = os.environ.get('SUPABASE_URL', '').rstrip('/')
    service_key = os.environ.get('SUPABASE_SERVICE_KEY', '').strip()

    if supabase_url and service_key:
        ruta_objeto = f"{carpeta}/{uuid.uuid4().hex[:8]}_{nombre_limpio}"
        endpoint = f"{supabase_url}/storage/v1/object/biblioteca-archivos/{ruta_objeto}"
        headers = {
            "apikey": service_key,
            "Authorization": f"Bearer {service_key}",
            "Content-Type": file_storage.mimetype or "application/octet-stream",
            "x-upsert": "true"
        }
        try:
            resp = requests.post(endpoint, headers=headers, data=file_storage.read(), timeout=30)
            if resp.status_code in (200, 201):
                return f"{supabase_url}/storage/v1/object/public/biblioteca-archivos/{ruta_objeto}"
        except Exception:
            pass
        return None

    # Respaldo si pruebas en tu PC local sin variables de Supabase
    carpeta_local = os.path.join(app.root_path, 'static', 'uploads')
    os.makedirs(carpeta_local, exist_ok=True)
    nombre_local = f"{uuid.uuid4().hex[:8]}_{nombre_limpio}"
    file_storage.save(os.path.join(carpeta_local, nombre_local))
    return nombre_local
    
@app.route('/')
def index():
    if session.get('usuario'):
        if session['usuario']['rol'] == 'ADMIN':
            return redirect(url_for('dashboard'))
        return redirect(url_for('alumno_inicio'))
    return redirect(url_for('catalogo'))

# -------------------------------------------------------------
# CATÁLOGO DE RECURSOS
# -------------------------------------------------------------
@app.route('/catalogo')
def catalogo():
    carrera_filtro = request.args.get('carrera', '').strip()
    busqueda = request.args.get('q', '').strip()

    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("SELECT carrera_id, nombre, codigo FROM Carreras ORDER BY carrera_id")
    carreras = [dict(carrera_id=r[0], nombre=r[1], codigo=r[2]) for r in cursor.fetchall()]

    query = """
    SELECT 
        l.libro_id, 
        l.titulo, 
        l.autor, 
        l.editorial, 
        l.anio_publicacion, 
        l.tipo_recurso, 
        l.archivo_pdf_url, 
        CAST(l.descripcion AS VARCHAR(MAX)) as descripcion,
        (SELECT COUNT(*) FROM Ejemplares e WHERE e.libro_id = l.libro_id AND e.estado_fisico != 'BAJA') as total_copias,
        (SELECT COUNT(*) FROM Ejemplares e WHERE e.libro_id = l.libro_id AND e.estado_fisico = 'DISPONIBLE') as disponibles,
        (SELECT TOP 1 e.ubicacion_estante FROM Ejemplares e WHERE e.libro_id = l.libro_id AND e.estado_fisico != 'BAJA') as estante,
        l.portada_url
    FROM Libros l
    WHERE 1=1
    """
    params = []

    if busqueda:
        query += " AND (l.titulo LIKE ? OR l.autor LIKE ?)"
        params.extend([f"%{busqueda}%", f"%{busqueda}%"])

    if carrera_filtro:
        query += """
        AND l.libro_id IN (
            SELECT lc.libro_id 
            FROM LibroCarrera lc 
            JOIN Carreras c ON lc.carrera_id = c.carrera_id 
            WHERE c.codigo = ?
        )
        """
        params.append(carrera_filtro)

    query += " ORDER BY l.titulo ASC"
    cursor.execute(query, params)
    filas = cursor.fetchall()

    libros = []
    for fila in filas:
        lid = fila[0]
        cursor.execute("""
            SELECT c.codigo 
            FROM LibroCarrera lc 
            JOIN Carreras c ON lc.carrera_id = c.carrera_id 
            WHERE lc.libro_id = ?
        """, (lid,))
        carreras_codigos = [c[0] for c in cursor.fetchall()]

        libros.append({
            'libro_id': fila[0],
            'titulo': fila[1],
            'autor': fila[2],
            'editorial': fila[3],
            'anio_publicacion': fila[4],
            'tipo_recurso': fila[5],
            'archivo_pdf_url': fila[6],
            'descripcion': fila[7],
            'total_copias': fila[8],
            'disponibles': fila[9],
            'estante': fila[10],
            'portada_url': fila[11] if len(fila) > 11 and fila[11] else None,
            'carreras_codigos': carreras_codigos
        })

    cursor.execute("SELECT COUNT(*) FROM Libros")
    total_libros = cursor.fetchone()[0]
    conn.close()

    return render_template(
        'catalogo.html',
        libros=libros,
        carreras=carreras,
        carrera_sel=carrera_filtro,
        busqueda=busqueda,
        total_libros=total_libros
    )

# -------------------------------------------------------------
# LOGIN Y LOGOUT
# -------------------------------------------------------------
@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        dni = request.form.get('dni', '').strip()
        password = request.form.get('password', '').strip()

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("""
            SELECT usuario_id, dni, nombres, apellidos, password_hash, rol, estado 
            FROM Usuarios 
            WHERE dni = ?
        """, (dni,))
        user = cursor.fetchone()
        conn.close()

        password_ok = False
        if user:
            stored = user.password_hash or ''
            if stored.startswith(('pbkdf2:', 'scrypt:')):
                password_ok = check_password_hash(stored, password)
            else:
                password_ok = (stored == password)
                if password_ok:
                    conn_upd = get_connection()
                    cur_upd = conn_upd.cursor()
                    cur_upd.execute(
                        "UPDATE Usuarios SET password_hash = ? WHERE usuario_id = ?",
                        (generate_password_hash(password), user.usuario_id)
                    )
                    conn_upd.commit()
                    conn_upd.close()

        if user and password_ok:
            if user.estado != 'ACTIVO':
                flash('Su cuenta se encuentra inhabilitada. Contacte a biblioteca.', 'danger')
                return render_template('login.html')

            session['usuario'] = {
                'id': user.usuario_id,
                'dni': user.dni,
                'nombres': f"{user.nombres} {user.apellidos}",
                'rol': user.rol
            }
            flash(f'¡Bienvenido(a) {user.nombres}!', 'success')
            
            if user.rol == 'ADMIN':
                return redirect(url_for('dashboard'))
            return redirect(url_for('alumno_inicio'))
        else:
            flash('DNI o contraseña incorrectos.', 'danger')

    return render_template('login.html')

@app.route('/logout')
def logout():
    session.pop('usuario', None)
    flash('Sesión cerrada correctamente.', 'info')
    return redirect(url_for('catalogo'))

# -------------------------------------------------------------
# ENTORNO DEL ALUMNO (Inicio, Mis Préstamos, Perfil y Lector)
# -------------------------------------------------------------
@app.route('/alumno/inicio')
def alumno_inicio():
    if not session.get('usuario') or session['usuario']['rol'] != 'ALUMNO':
        flash('Debe iniciar sesión como estudiante.', 'warning')
        return redirect(url_for('login'))

    usuario_id = session['usuario']['id']
    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("""
        SELECT u.usuario_id, u.dni, u.nombres, u.apellidos, c.carrera_id, c.nombre as carrera_nombre, c.codigo as carrera_codigo, u.ciclo, u.estado
        FROM Usuarios u
        LEFT JOIN Carreras c ON u.carrera_id = c.carrera_id
        WHERE u.usuario_id = ?
    """, (usuario_id,))
    row = cursor.fetchone()
    alumno = {
        'usuario_id': row[0], 'dni': row[1], 'nombres': row[2], 'apellidos': row[3],
        'carrera_id': row[4], 'carrera_nombre': row[5], 'carrera_codigo': row[6],
        'ciclo': row[7], 'estado': row[8]
    }

    cursor.execute("SELECT COUNT(*) FROM Prestamos WHERE usuario_id = ? AND estado = 'ACTIVO'", (usuario_id,))
    prestamos_activos_conteo = cursor.fetchone()[0]

    cursor.execute("""
        SELECT l.libro_id, l.titulo, l.autor, l.anio_publicacion, l.tipo_recurso, l.archivo_pdf_url,
               CAST(l.descripcion AS VARCHAR(MAX)) as descripcion,
               (SELECT COUNT(*) FROM Ejemplares e WHERE e.libro_id = l.libro_id AND e.estado_fisico = 'DISPONIBLE') as disponibles
        FROM Libros l
        JOIN LibroCarrera lc ON l.libro_id = lc.libro_id
        WHERE lc.carrera_id = ?
        ORDER BY l.titulo ASC
    """, (alumno['carrera_id'],))
    recomendados = [
        dict(
            libro_id=r[0], titulo=r[1], autor=r[2], anio_publicacion=r[3],
            tipo_recurso=r[4], archivo_pdf_url=r[5], descripcion=r[6], disponibles=r[7]
        )
        for r in cursor.fetchall()
    ]

    conn.close()

    return render_template(
        'alumno_inicio.html',
        alumno=alumno,
        prestamos_activos_conteo=prestamos_activos_conteo,
        recomendados=recomendados
    )

@app.route('/alumno/mis-prestamos')
def alumno_prestamos():
    if not session.get('usuario') or session['usuario']['rol'] != 'ALUMNO':
        return redirect(url_for('login'))

    usuario_id = session['usuario']['id']
    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("""
        SELECT u.usuario_id, u.dni, u.nombres, u.apellidos, c.nombre as carrera_nombre, u.ciclo, u.estado
        FROM Usuarios u
        LEFT JOIN Carreras c ON u.carrera_id = c.carrera_id
        WHERE u.usuario_id = ?
    """, (usuario_id,))
    row = cursor.fetchone()
    alumno = {
        'usuario_id': row[0], 'dni': row[1], 'nombres': row[2], 'apellidos': row[3],
        'carrera_nombre': row[4], 'ciclo': row[5], 'estado': row[6]
    }

    cursor.execute("""
        SELECT p.prestamo_id, l.titulo, l.autor, e.codigo_patrimonio, p.fecha_prestamo, p.fecha_devolucion_prevista,
               DATEDIFF(day, p.fecha_devolucion_prevista, GETDATE()) as dias_retraso
        FROM Prestamos p
        JOIN Ejemplares e ON p.ejemplar_id = e.ejemplar_id
        JOIN Libros l ON e.libro_id = l.libro_id
        WHERE p.usuario_id = ? AND p.estado = 'ACTIVO'
        ORDER BY p.fecha_devolucion_prevista ASC
    """, (usuario_id,))
    prestamos_activos = [
        dict(
            prestamo_id=r[0], titulo=r[1], autor=r[2], codigo_patrimonio=r[3],
            fecha_prestamo=r[4], fecha_devolucion_prevista=r[5], dias_retraso=r[6]
        )
        for r in cursor.fetchall()
    ]

    # Últimas lecturas digitales del estudiante
    cursor.execute("""
        SELECT TOP 5 l.libro_id, l.titulo, l.autor, MAX(ad.fecha_acceso) as ultima_lectura
        FROM AccesosDigitales ad
        JOIN Libros l ON ad.libro_id = l.libro_id
        WHERE ad.usuario_id = ?
        GROUP BY l.libro_id, l.titulo, l.autor
        ORDER BY ultima_lectura DESC
    """, (usuario_id,))
    lecturas_digitales = [
        dict(libro_id=r[0], titulo=r[1], autor=r[2], fecha_acceso=r[3])
        for r in cursor.fetchall()
    ]

    cursor.execute("""
        SELECT l.titulo, e.codigo_patrimonio, p.fecha_devolucion_real
        FROM Prestamos p
        JOIN Ejemplares e ON p.ejemplar_id = e.ejemplar_id
        JOIN Libros l ON e.libro_id = l.libro_id
        WHERE p.usuario_id = ? AND p.estado = 'DEVUELTO'
        ORDER BY p.fecha_devolucion_real DESC
    """, (usuario_id,))
    historial_devueltos = [
        dict(titulo=r[0], codigo_patrimonio=r[1], fecha_devolucion_real=r[2])
        for r in cursor.fetchall()
    ]

    conn.close()

    return render_template(
        'alumno_prestamos.html',
        alumno=alumno,
        prestamos_activos=prestamos_activos,
        lecturas_digitales=lecturas_digitales,
        historial_devueltos=historial_devueltos
    )

@app.route('/alumno/perfil', methods=['GET', 'POST'])
def alumno_perfil():
    if not session.get('usuario') or session['usuario']['rol'] != 'ALUMNO':
        return redirect(url_for('login'))

    usuario_id = session['usuario']['id']
    conn = get_connection()
    cursor = conn.cursor()

    if request.method == 'POST':
        actual = request.form.get('password_actual', '').strip()
        nueva = request.form.get('password_nueva', '').strip()
        confirmar = request.form.get('password_confirmar', '').strip()

        cursor.execute("SELECT password_hash FROM Usuarios WHERE usuario_id = ?", (usuario_id,))
        fila = cursor.fetchone()
        stored = (fila[0] or '') if fila else ''

        if stored.startswith(('pbkdf2:', 'scrypt:')):
            actual_ok = check_password_hash(stored, actual)
        else:
            actual_ok = (stored == actual)

        if not actual_ok:
            flash('La contraseña actual ingresada es incorrecta.', 'danger')
        elif nueva != confirmar:
            flash('La nueva contraseña y la confirmación no coinciden.', 'warning')
        elif len(nueva) < 6:
            flash('La nueva contraseña debe tener al menos 6 caracteres.', 'warning')
        else:
            cursor.execute(
                "UPDATE Usuarios SET password_hash = ? WHERE usuario_id = ?",
                (generate_password_hash(nueva), usuario_id)
            )
            conn.commit()
            flash('¡Tu contraseña ha sido actualizada con éxito!', 'success')

    cursor.execute("""
        SELECT u.dni, u.nombres, u.apellidos, c.nombre as carrera_nombre, u.ciclo, u.rol
        FROM Usuarios u
        LEFT JOIN Carreras c ON u.carrera_id = c.carrera_id
        WHERE u.usuario_id = ?
    """, (usuario_id,))
    r = cursor.fetchone()
    alumno = {
        'dni': r[0], 'nombres': r[1], 'apellidos': r[2], 'carrera_nombre': r[3],
        'ciclo': r[4], 'rol': r[5]
    }
    conn.close()

    return render_template('alumno_perfil.html', alumno=alumno)

@app.route('/leer/<int:libro_id>')
def leer_libro(libro_id):
    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("SELECT libro_id, titulo, autor, archivo_pdf_url FROM Libros WHERE libro_id = ?", (libro_id,))
    r = cursor.fetchone()
    if not r:
        conn.close()
        flash('El recurso bibliográfico no existe.', 'warning')
        return redirect(url_for('catalogo'))

    libro = {'libro_id': r[0], 'titulo': r[1], 'autor': r[2], 'archivo_pdf_url': r[3]}

    if session.get('usuario'):
        uid = session['usuario']['id']
        ip = request.remote_addr
        cursor.execute("""
            INSERT INTO AccesosDigitales (usuario_id, libro_id, fecha_acceso, direccion_ip)
            VALUES (?, ?, GETDATE(), ?)
        """, (uid, libro_id, ip))
        conn.commit()

    conn.close()
    return render_template('visor.html', libro=libro)

# -------------------------------------------------------------
# DASHBOARD DE CONTROL (Admin)
# -------------------------------------------------------------
@app.route('/admin/dashboard')
def dashboard():
    if not session.get('usuario') or session['usuario']['rol'] != 'ADMIN':
        flash('Acceso restringido para el administrador.', 'warning')
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("SELECT COUNT(*) FROM Libros")
    total_titulos = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM Ejemplares WHERE estado_fisico != 'BAJA'")
    total_copias = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM Ejemplares WHERE estado_fisico = 'DISPONIBLE'")
    copias_disponibles = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM Prestamos WHERE estado = 'ACTIVO'")
    prestamos_activos_total = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM Prestamos WHERE estado = 'ACTIVO' AND fecha_devolucion_prevista < GETDATE()")
    prestamos_vencidos_total = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM Usuarios WHERE rol = 'ALUMNO'")
    total_alumnos = cursor.fetchone()[0]

    cursor.execute("""
        SELECT c.codigo, c.nombre, COUNT(u.usuario_id) as total
        FROM Carreras c
        LEFT JOIN Usuarios u ON c.carrera_id = u.carrera_id AND u.rol = 'ALUMNO'
        GROUP BY c.codigo, c.nombre, c.carrera_id
        ORDER BY c.carrera_id
    """)
    resumen_carreras = [dict(codigo=r[0], nombre=r[1], total_alumnos=r[2]) for r in cursor.fetchall()]

    cursor.execute("""
        SELECT p.prestamo_id, u.dni, u.nombres, u.apellidos, c.codigo as carrera_codigo, u.ciclo,
               l.titulo, e.codigo_patrimonio, p.fecha_prestamo, p.fecha_devolucion_prevista,
               DATEDIFF(day, p.fecha_devolucion_prevista, GETDATE()) as dias_retraso
        FROM Prestamos p
        JOIN Usuarios u ON p.usuario_id = u.usuario_id
        JOIN Ejemplares e ON p.ejemplar_id = e.ejemplar_id
        JOIN Libros l ON e.libro_id = l.libro_id
        LEFT JOIN Carreras c ON u.carrera_id = c.carrera_id
        WHERE p.estado = 'ACTIVO'
        ORDER BY p.fecha_devolucion_prevista ASC
    """)
    reporte_prestamos = [
        dict(
            prestamo_id=r[0], dni=r[1], nombres=r[2], apellidos=r[3], carrera_codigo=r[4], ciclo=r[5],
            titulo=r[6], codigo_patrimonio=r[7], fecha_prestamo=r[8], fecha_devolucion_prevista=r[9],
            dias_retraso=r[10]
        )
        for r in cursor.fetchall()
    ]
    conn.close()

    return render_template(
        'dashboard.html',
        total_titulos=total_titulos,
        total_copias=total_copias,
        copias_disponibles=copias_disponibles,
        prestamos_activos_total=prestamos_activos_total,
        prestamos_vencidos_total=prestamos_vencidos_total,
        total_alumnos=total_alumnos,
        resumen_carreras=resumen_carreras,
        reporte_prestamos=reporte_prestamos
    )

@app.route('/admin/reporte/excel')
def exportar_reporte_excel():
    if not session.get('usuario') or session['usuario']['rol'] != 'ADMIN':
        flash('Acceso restringido para el administrador.', 'warning')
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("""
        SELECT u.dni, u.nombres, u.apellidos, COALESCE(c.codigo, '-'), u.ciclo,
               l.titulo, e.codigo_patrimonio, p.fecha_prestamo, p.fecha_devolucion_prevista
        FROM Prestamos p
        JOIN Usuarios u ON p.usuario_id = u.usuario_id
        JOIN Ejemplares e ON p.ejemplar_id = e.ejemplar_id
        JOIN Libros l ON e.libro_id = l.libro_id
        LEFT JOIN Carreras c ON u.carrera_id = c.carrera_id
        WHERE p.estado = 'ACTIVO'
        ORDER BY p.fecha_devolucion_prevista ASC
    """)
    prestamos = cursor.fetchall()

    cursor.execute("""
        SELECT c.nombre, c.codigo, COUNT(u.usuario_id)
        FROM Carreras c
        LEFT JOIN Usuarios u ON c.carrera_id = u.carrera_id AND u.rol = 'ALUMNO'
        GROUP BY c.nombre, c.codigo, c.carrera_id
        ORDER BY c.carrera_id
    """)
    carreras_res = cursor.fetchall()

    cursor.execute("""
        SELECT estado_fisico, COUNT(*)
        FROM Ejemplares
        GROUP BY estado_fisico
    """)
    inventario_res = cursor.fetchall()
    conn.close()

    wb = openpyxl.Workbook()
    header_fill = PatternFill(start_color="1E3A5F", end_color="1E3A5F", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)
    mora_fill = PatternFill(start_color="FDE2E1", end_color="FDE2E1", fill_type="solid")
    mora_font = Font(color="9B1C1C", bold=True)

    # --- HOJA 1: PRÉSTAMOS ACTIVOS ---
    ws1 = wb.active
    ws1.title = "Préstamos Activos"
    ws1.append(["IESTP UTCUBAMBA - REPORTE DE PRÉSTAMOS ACTIVOS (SIGEB)"])
    ws1["A1"].font = Font(size=13, bold=True)
    ws1.append([f"Generado: {ahora_peru().strftime('%d/%m/%Y %H:%M')}"])
    ws1.append([])

    encabezados1 = ["DNI", "Estudiante", "Carrera", "Ciclo", "Libro", "Código Ejemplar", "Fecha Préstamo", "Vencimiento", "Días Retraso", "Estado"]
    ws1.append(encabezados1)
    for col in range(1, len(encabezados1) + 1):
        c = ws1.cell(row=4, column=col)
        c.fill = header_fill
        c.font = header_font
        c.alignment = Alignment(horizontal="center")

    hoy = ahora_peru().date()
    for r in prestamos:
        f_pres = r[7].strftime('%d/%m/%Y') if hasattr(r[7], 'strftime') else str(r[7] or '')
        f_prev_dt = r[8]
        f_prev = f_prev_dt.strftime('%d/%m/%Y') if hasattr(f_prev_dt, 'strftime') else str(f_prev_dt or '')
        dias_retraso = max(0, (hoy - f_prev_dt.date()).days) if hasattr(f_prev_dt, 'date') else 0
        estado_txt = "VENCIDO" if dias_retraso > 0 else "AL DÍA"

        ws1.append([r[0], f"{r[1]} {r[2]}", r[3], r[4], r[5], r[6], f_pres, f_prev, dias_retraso, estado_txt])
        if dias_retraso > 0:
            for col in range(1, 11):
                cell = ws1.cell(row=ws1.max_row, column=col)
                cell.fill = mora_fill
                cell.font = mora_font

    for col_cells in ws1.columns:
        max_len = max(len(str(cell.value or "")) for cell in col_cells)
        ws1.column_dimensions[col_cells[0].column_letter].width = min(max_len + 4, 40)

    # --- HOJA 2: RESUMEN INSTITUCIONAL ---
    ws2 = wb.create_sheet(title="Resumen Inventario")
    ws2.append(["RESUMEN POR CARRERA"])
    ws2["A1"].font = Font(size=12, bold=True)
    ws2.append(["Carrera", "Código", "Alumnos Registrados"])
    for col in range(1, 4):
        ws2.cell(row=2, column=col).fill = header_fill
        ws2.cell(row=2, column=col).font = header_font

    for cr in carreras_res:
        ws2.append([cr[0], cr[1], cr[2]])

    ws2.append([])
    ws2.append(["ESTADO DE EJEMPLARES FÍSICOS"])
    row_titulo = ws2.max_row
    ws2.cell(row=row_titulo, column=1).font = Font(size=12, bold=True)
    ws2.append(["Estado Físico", "Cantidad"])
    row_hdr = ws2.max_row
    for col in range(1, 3):
        ws2.cell(row=row_hdr, column=col).fill = header_fill
        ws2.cell(row=row_hdr, column=col).font = header_font

    for inv in inventario_res:
        ws2.append([inv[0], inv[1]])

    for col_cells in ws2.columns:
        max_len = max(len(str(cell.value or "")) for cell in col_cells)
        ws2.column_dimensions[col_cells[0].column_letter].width = min(max_len + 4, 40)

    output = BytesIO()
    wb.save(output)
    output.seek(0)
    nombre_archivo = f"Reporte_SIGEB_{ahora_peru().strftime('%Y%m%d_%H%M')}.xlsx"

    return send_file(
        output,
        as_attachment=True,
        download_name=nombre_archivo,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )

@app.route('/admin/reporte/pdf')
def exportar_reporte_pdf():
    if not session.get('usuario') or session['usuario']['rol'] != 'ADMIN':
        flash('Acceso restringido para el administrador.', 'warning')
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("""
        SELECT u.dni, u.nombres, u.apellidos, COALESCE(c.codigo, '-'), u.ciclo,
               l.titulo, e.codigo_patrimonio, p.fecha_prestamo, p.fecha_devolucion_prevista
        FROM Prestamos p
        JOIN Usuarios u ON p.usuario_id = u.usuario_id
        JOIN Ejemplares e ON p.ejemplar_id = e.ejemplar_id
        JOIN Libros l ON e.libro_id = l.libro_id
        LEFT JOIN Carreras c ON u.carrera_id = c.carrera_id
        WHERE p.estado = 'ACTIVO'
        ORDER BY p.fecha_devolucion_prevista ASC
    """)
    prestamos = cursor.fetchall()
    conn.close()

    output = BytesIO()
    doc = SimpleDocTemplate(output, pagesize=landscape(letter), topMargin=36, bottomMargin=36, leftMargin=30, rightMargin=30)
    styles = getSampleStyleSheet()
    elementos = []

    elementos.append(Paragraph("<b>IESTP UTCUBAMBA — REPORTE OFICIAL DE PRÉSTAMOS (SIGEB)</b>", styles['Title']))
    elementos.append(Paragraph(f"Generado el: {ahora_peru().strftime('%d/%m/%Y %H:%M')} (Hora Perú) &nbsp;|&nbsp; Total activos: {len(prestamos)}", styles['Normal']))
    elementos.append(Spacer(1, 14))

    datos_tabla = [["DNI", "Estudiante", "Carrera", "Ciclo", "Libro", "Código", "Préstamo", "Vencimiento", "Estado"]]
    estilos_tabla = [
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1E3A5F')),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, 0), 9),
        ('ALIGN', (0, 0), (-1, 0), 'CENTER'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#CBD5E1')),
        ('FONTSIZE', (0, 1), (-1, -1), 8),
        ('TOPPADDING', (0, 0), (-1, -1), 5),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
    ]

    hoy = ahora_peru().date()
    if not prestamos:
        datos_tabla.append(["-", "No hay préstamos activos ni morosos en este momento.", "-", "-", "-", "-", "-", "-", "AL DÍA"])
    else:
        for idx, r in enumerate(prestamos, start=1):
            f_pres = r[7].strftime('%d/%m/%Y') if hasattr(r[7], 'strftime') else str(r[7] or '')
            f_prev_dt = r[8]
            f_prev = f_prev_dt.strftime('%d/%m/%Y') if hasattr(f_prev_dt, 'strftime') else str(f_prev_dt or '')
            dias_retraso = max(0, (hoy - f_prev_dt.date()).days) if hasattr(f_prev_dt, 'date') else 0
            estado_txt = f"VENCIDO (+{dias_retraso}d)" if dias_retraso > 0 else "AL DÍA"

            datos_tabla.append([
                str(r[0]),
                Paragraph(f"{r[1]} {r[2]}", styles['Normal']),
                str(r[3]),
                str(r[4]),
                Paragraph(str(r[5]), styles['Normal']),
                str(r[6]),
                f_pres,
                f_prev,
                estado_txt
            ])
            if dias_retraso > 0:
                estilos_tabla.append(('BACKGROUND', (0, idx), (-1, idx), colors.HexColor('#FDE2E1')))
                estilos_tabla.append(('TEXTCOLOR', (-1, idx), (-1, idx), colors.HexColor('#9B1C1C')))

    tabla = Table(datos_tabla, colWidths=[55, 130, 50, 35, 185, 75, 65, 65, 72])
    tabla.setStyle(TableStyle(estilos_tabla))
    elementos.append(tabla)

    doc.build(elementos)
    output.seek(0)
    nombre_archivo = f"Reporte_SIGEB_{ahora_peru().strftime('%Y%m%d_%H%M')}.pdf"

    return send_file(
        output,
        as_attachment=True,
        download_name=nombre_archivo,
        mimetype="application/pdf"
    )

@app.route('/admin/perfil', methods=['GET', 'POST'])
def admin_perfil():
    if not session.get('usuario') or session['usuario']['rol'] != 'ADMIN':
        flash('Acceso restringido para el administrador.', 'warning')
        return redirect(url_for('login'))

    usuario_id = session['usuario']['id']
    conn = get_connection()
    cursor = conn.cursor()

    if request.method == 'POST':
        actual = request.form.get('password_actual', '').strip()
        nueva = request.form.get('password_nueva', '').strip()
        confirmar = request.form.get('password_confirmar', '').strip()

        cursor.execute("SELECT password_hash FROM Usuarios WHERE usuario_id = ?", (usuario_id,))
        fila = cursor.fetchone()
        stored = (fila[0] or '') if fila else ''

        if stored.startswith(('pbkdf2:', 'scrypt:')):
            actual_ok = check_password_hash(stored, actual)
        else:
            actual_ok = (stored == actual)

        if not actual_ok:
            flash('La contraseña actual ingresada es incorrecta.', 'danger')
        elif nueva != confirmar:
            flash('La nueva contraseña y la confirmación no coinciden.', 'warning')
        elif len(nueva) < 6:
            flash('La nueva contraseña debe tener al menos 6 caracteres.', 'warning')
        else:
            cursor.execute(
                "UPDATE Usuarios SET password_hash = ? WHERE usuario_id = ?",
                (generate_password_hash(nueva), usuario_id)
            )
            conn.commit()
            flash('¡Contraseña del administrador actualizada con éxito!', 'success')

    cursor.execute("""
        SELECT dni, nombres, apellidos, rol, estado
        FROM Usuarios
        WHERE usuario_id = ?
    """, (usuario_id,))
    r = cursor.fetchone()
    admin = {
        'dni': r[0],
        'nombres': r[1],
        'apellidos': r[2],
        'rol': r[3],
        'estado': r[4]
    }
    conn.close()

    return render_template('admin_perfil.html', admin=admin)

# -------------------------------------------------------------
# MOSTRADOR DEL ADMINISTRADOR
# -------------------------------------------------------------
@app.route('/admin/mostrador')
def mostrador():
    if not session.get('usuario') or session['usuario']['rol'] != 'ADMIN':
        flash('Acceso restringido para el administrador.', 'warning')
        return redirect(url_for('login'))

    dni_buscado = request.args.get('dni', '').strip()
    alumno = None

    conn = get_connection()
    cursor = conn.cursor()

    if dni_buscado:
        cursor.execute("""
            SELECT u.usuario_id, u.dni, u.nombres, u.apellidos, c.nombre as carrera_nombre, u.ciclo,
                   (SELECT COUNT(*) FROM Prestamos p WHERE p.usuario_id = u.usuario_id AND p.estado = 'ACTIVO') as prestamos_activos
            FROM Usuarios u
            LEFT JOIN Carreras c ON u.carrera_id = c.carrera_id
            WHERE u.dni = ? AND u.rol = 'ALUMNO' AND u.estado = 'ACTIVO'
        """, (dni_buscado,))
        row = cursor.fetchone()
        if row:
            alumno = {
                'usuario_id': row[0],
                'dni': row[1],
                'nombres': row[2],
                'apellidos': row[3],
                'carrera_nombre': row[4],
                'ciclo': row[5],
                'prestamos_activos': row[6]
            }

    cursor.execute("""
        SELECT e.ejemplar_id, l.titulo, e.codigo_patrimonio, e.ubicacion_estante
        FROM Ejemplares e
        JOIN Libros l ON e.libro_id = l.libro_id
        WHERE e.estado_fisico = 'DISPONIBLE'
        ORDER BY l.titulo ASC
    """)
    ejemplares_libres = [
        dict(ejemplar_id=r[0], titulo=r[1], codigo_patrimonio=r[2], ubicacion_estante=r[3])
        for r in cursor.fetchall()
    ]

    cursor.execute("""
        SELECT p.prestamo_id, u.nombres, u.apellidos, u.dni, l.titulo, e.codigo_patrimonio, p.fecha_devolucion_prevista
        FROM Prestamos p
        JOIN Usuarios u ON p.usuario_id = u.usuario_id
        JOIN Ejemplares e ON p.ejemplar_id = e.ejemplar_id
        JOIN Libros l ON e.libro_id = l.libro_id
        WHERE p.estado = 'ACTIVO'
        ORDER BY p.fecha_prestamo DESC
    """)
    prestamos_activos = [
        dict(
            prestamo_id=r[0],
            nombres=r[1],
            apellidos=r[2],
            dni=r[3],
            titulo=r[4],
            codigo_patrimonio=r[5],
            fecha_devolucion_prevista=r[6]
        )
        for r in cursor.fetchall()
    ]
    conn.close()

    return render_template(
        'mostrador.html',
        alumno=alumno,
        dni_buscado=dni_buscado,
        ejemplares_libres=ejemplares_libres,
        prestamos_activos=prestamos_activos
    )

@app.route('/admin/prestar', methods=['POST'])
def registrar_prestamo():
    if not session.get('usuario') or session['usuario']['rol'] != 'ADMIN':
        return redirect(url_for('login'))

    usuario_id = request.form.get('usuario_id', '').strip()
    ejemplar_id = request.form.get('ejemplar_id', '').strip()
    dni = request.form.get('dni', '').strip()

    try:
        u_id = int(usuario_id)
        e_id = int(ejemplar_id)
    except (ValueError, TypeError):
        flash('Debe seleccionar un alumno y un ejemplar válidos.', 'warning')
        return redirect(url_for('mostrador', dni=dni))

    conn = get_connection()
    cursor = conn.cursor()

    try:
        # 1. Verificar que el alumno exista y esté ACTIVO
        cursor.execute(
            "SELECT estado FROM Usuarios WHERE usuario_id = ? AND rol = 'ALUMNO'",
            (u_id,)
        )
        alumno_row = cursor.fetchone()
        if not alumno_row or alumno_row[0] != 'ACTIVO':
            flash('Operación denegada: El estudiante no existe o está inhabilitado.', 'danger')
            return redirect(url_for('mostrador', dni=dni))

        # 2. Bloqueo automático por morosidad (préstamos vencidos)
        ahora = ahora_peru()
        cursor.execute(
            "SELECT COUNT(*) FROM Prestamos WHERE usuario_id = ? AND estado = 'ACTIVO' AND fecha_devolucion_prevista < ?",
            (u_id, ahora)
        )
        vencidos = cursor.fetchone()[0]
        if vencidos > 0:
            flash('Operación denegada: El alumno tiene préstamo(s) vencido(s). Debe regularizar su devolución primero.', 'danger')
            return redirect(url_for('mostrador', dni=dni))

        # 3. Límite máximo de 2 libros activos
        cursor.execute(
            "SELECT COUNT(*) FROM Prestamos WHERE usuario_id = ? AND estado = 'ACTIVO'",
            (u_id,)
        )
        activos = cursor.fetchone()[0]
        if activos >= 2:
            flash('Operación denegada: El alumno ya tiene 2 libros en préstamo.', 'danger')
            return redirect(url_for('mostrador', dni=dni))

        # 4. Verificar que la copia física siga DISPONIBLE (evita doble préstamo por recarga)
        cursor.execute(
            "SELECT estado_fisico FROM Ejemplares WHERE ejemplar_id = ?",
            (e_id,)
        )
        ej_row = cursor.fetchone()
        if not ej_row or ej_row[0] != 'DISPONIBLE':
            flash('Este ejemplar ya no está disponible para préstamo.', 'warning')
            return redirect(url_for('mostrador', dni=dni))

        fecha_limite = ahora + timedelta(days=7)

        cursor.execute("""
            INSERT INTO Prestamos (usuario_id, ejemplar_id, fecha_prestamo, fecha_devolucion_prevista, estado)
            VALUES (?, ?, ?, ?, 'ACTIVO')
        """, (u_id, e_id, ahora, fecha_limite))

        cursor.execute(
            "UPDATE Ejemplares SET estado_fisico = 'PRESTADO' WHERE ejemplar_id = ?",
            (e_id,)
        )
        conn.commit()
        flash('¡Préstamo registrado exitosamente y carnet retenido en mostrador!', 'success')
    except Exception:
        conn.rollback()
        flash('Ocurrió un error al registrar el préstamo. Intente nuevamente.', 'danger')
    finally:
        conn.close()

    return redirect(url_for('mostrador', dni=dni))

@app.route('/admin/devolver/<int:prestamo_id>', methods=['POST'])
def registrar_devolucion(prestamo_id):
    if not session.get('usuario') or session['usuario']['rol'] != 'ADMIN':
        return redirect(url_for('login'))

    estado_retorno = request.form.get('estado_retorno', 'DISPONIBLE')

    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("SELECT ejemplar_id FROM Prestamos WHERE prestamo_id = ?", (prestamo_id,))
    fila = cursor.fetchone()
    if fila:
        ejemplar_id = fila[0]
        cursor.execute("""
            UPDATE Prestamos 
            SET estado = 'DEVUELTO', fecha_devolucion_real = GETDATE(), observaciones = ?
            WHERE prestamo_id = ?
        """, (f"Retornado en condición: {estado_retorno}", prestamo_id))

        cursor.execute("UPDATE Ejemplares SET estado_fisico = ? WHERE ejemplar_id = ?", (estado_retorno, ejemplar_id))
        conn.commit()
        
        if estado_retorno == 'DISPONIBLE':
            flash('¡Libro recibido en buen estado! Ejemplar disponible en sala. Entregue su carnet físico al alumno.', 'success')
        else:
            flash('Libro registrado como DAÑADO y enviado a MANTENIMIENTO. Entregue o retenga el carnet según evaluación.', 'warning')

    conn.close()
    return redirect(url_for('mostrador'))

# -------------------------------------------------------------
# GESTIÓN DE ESTUDIANTES
# -------------------------------------------------------------
def parse_ciclo(val):
    if not val:
        return 1
    s = str(val).strip().upper()
    roman_map = {
        'I': 1, 'II': 2, 'III': 3, 'IV': 4, 'V': 5, 'VI': 6,
        'PRIMERO': 1, 'SEGUNDO': 2, 'TERCERO': 3, 'CUARTO': 4, 'QUINTO': 5, 'SEXTO': 6,
        '1': 1, '2': 2, '3': 3, '4': 4, '5': 5, '6': 6
    }
    if s in roman_map:
        return roman_map[s]
    m = re.search(r'\b(VI|IV|V|III|II|I)\b', s)
    if m:
        return roman_map[m.group(1)]
    m_num = re.search(r'\d+', s)
    if m_num:
        n = int(m_num.group())
        if 1 <= n <= 10:
            return n
    for k in ['VI', 'IV', 'V', 'III', 'II', 'I']:
        if k in s:
            return roman_map[k]
    return 1

@app.route('/admin/alumnos', methods=['GET', 'POST'])
def listar_alumnos():
    if request.method == 'POST':
        return crear_alumno()

    if not session.get('usuario') or session['usuario']['rol'] != 'ADMIN':
        flash('Acceso restringido para el administrador.', 'warning')
        return redirect(url_for('login'))

    busqueda = request.args.get('q', '').strip()
    carrera_filtro = request.args.get('carrera', '').strip()

    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("SELECT carrera_id, nombre, codigo FROM Carreras ORDER BY carrera_id")
    carreras = [dict(carrera_id=r[0], nombre=r[1], codigo=r[2]) for r in cursor.fetchall()]

    query = """
    SELECT u.usuario_id, u.dni, u.nombres, u.apellidos, u.ciclo, u.estado, u.carrera_id,
           c.nombre as carrera_nombre, c.codigo as carrera_codigo,
           (SELECT COUNT(*) FROM Prestamos p WHERE p.usuario_id = u.usuario_id AND p.estado = 'ACTIVO') as prestamos_activos
    FROM Usuarios u
    LEFT JOIN Carreras c ON u.carrera_id = c.carrera_id
    WHERE u.rol = 'ALUMNO'
    """
    params = []

    if busqueda:
        query += " AND (u.dni LIKE ? OR u.nombres LIKE ? OR u.apellidos LIKE ?)"
        params.extend([f"%{busqueda}%", f"%{busqueda}%", f"%{busqueda}%"])

    if carrera_filtro and carrera_filtro.isdigit():
        query += " AND u.carrera_id = ?"
        params.append(int(carrera_filtro))

    query += " ORDER BY u.apellidos ASC, u.nombres ASC"
    cursor.execute(query, params)

    alumnos = [
        dict(
            usuario_id=r[0], dni=r[1], nombres=r[2], apellidos=r[3], ciclo=r[4],
            estado=r[5], carrera_id=r[6], carrera_nombre=r[7], carrera_codigo=r[8],
            prestamos_activos=r[9]
        )
        for r in cursor.fetchall()
    ]
    conn.close()

    return render_template('alumnos.html', alumnos=alumnos, carreras=carreras, busqueda=busqueda, carrera_sel=carrera_filtro)
@app.route('/admin/alumnos/excel')
def exportar_alumnos_excel():
    if not session.get('usuario') or session['usuario']['rol'] != 'ADMIN':
        flash('Acceso restringido para el administrador.', 'warning')
        return redirect(url_for('login'))

    busqueda = request.args.get('q', '').strip()
    carrera_filtro = request.args.get('carrera', '').strip()

    conn = get_connection()
    cursor = conn.cursor()

    carrera_titulo = "TODAS LAS CARRERAS"
    if carrera_filtro and carrera_filtro.isdigit():
        cursor.execute("SELECT codigo, nombre FROM Carreras WHERE carrera_id = ?", (int(carrera_filtro),))
        c_row = cursor.fetchone()
        if c_row:
            carrera_titulo = f"{c_row[0]} - {c_row[1]}"

    query = """
        SELECT u.dni, u.apellidos, u.nombres, COALESCE(c.codigo, '-'), COALESCE(c.nombre, '-'), u.ciclo, u.estado
        FROM Usuarios u
        LEFT JOIN Carreras c ON u.carrera_id = c.carrera_id
        WHERE u.rol = 'ALUMNO'
    """
    params = []
    if busqueda:
        query += " AND (u.dni LIKE ? OR u.nombres LIKE ? OR u.apellidos LIKE ?)"
        params.extend([f"%{busqueda}%", f"%{busqueda}%", f"%{busqueda}%"])
    if carrera_filtro and carrera_filtro.isdigit():
        query += " AND u.carrera_id = ?"
        params.append(int(carrera_filtro))

    query += " ORDER BY COALESCE(c.codigo, ''), u.ciclo ASC, u.apellidos ASC, u.nombres ASC"
    cursor.execute(query, params)
    filas = cursor.fetchall()
    conn.close()

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Padrón de Estudiantes"

    header_fill = PatternFill(start_color="0F2B48", end_color="0F2B48", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)
    ok_fill = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")
    bad_fill = PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid")

    ws.append([f"IESTP UTCUBAMBA — PADRÓN DE ESTUDIANTES ({carrera_titulo})"])
    ws["A1"].font = Font(size=13, bold=True, color="0F2B48")
    ws.append([f"Generado el: {ahora_peru().strftime('%d/%m/%Y %H:%M')} (Hora Perú) | Total estudiantes: {len(filas)}"])
    ws.append([])

    encabezados = ["N°", "DNI", "Apellidos", "Nombres", "Carrera", "Programa de Estudios", "Ciclo", "Estado"]
    ws.append(encabezados)
    for col in range(1, len(encabezados) + 1):
        c = ws.cell(row=4, column=col)
        c.fill = header_fill
        c.font = header_font
        c.alignment = Alignment(horizontal="center", vertical="center")

    for idx, r in enumerate(filas, start=1):
        estado = r[6]
        ws.append([idx, r[0], r[1], r[2], r[3], r[4], f"Ciclo {r[5]}", estado])
        cell_est = ws.cell(row=ws.max_row, column=8)
        cell_est.alignment = Alignment(horizontal="center")
        if estado == 'ACTIVO':
            cell_est.fill = ok_fill
        else:
            cell_est.fill = bad_fill

    for col_cells in ws.columns:
        max_len = max(len(str(cell.value or "")) for cell in col_cells)
        ws.column_dimensions[col_cells[0].column_letter].width = min(max_len + 4, 42)

    output = BytesIO()
    wb.save(output)
    output.seek(0)
    nombre = f"Estudiantes_SIGEB_{ahora_peru().strftime('%Y%m%d_%H%M')}.xlsx"

    return send_file(
        output,
        as_attachment=True,
        download_name=nombre,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )

@app.route('/admin/alumnos/pdf')
def exportar_alumnos_pdf():
    if not session.get('usuario') or session['usuario']['rol'] != 'ADMIN':
        flash('Acceso restringido para el administrador.', 'warning')
        return redirect(url_for('login'))

    busqueda = request.args.get('q', '').strip()
    carrera_filtro = request.args.get('carrera', '').strip()

    conn = get_connection()
    cursor = conn.cursor()

    carrera_titulo = "TODAS LAS CARRERAS"
    if carrera_filtro and carrera_filtro.isdigit():
        cursor.execute("SELECT codigo, nombre FROM Carreras WHERE carrera_id = ?", (int(carrera_filtro),))
        c_row = cursor.fetchone()
        if c_row:
            carrera_titulo = f"{c_row[0]} - {c_row[1]}"

    query = """
        SELECT u.dni, u.apellidos, u.nombres, COALESCE(c.codigo, '-'), u.ciclo, u.estado
        FROM Usuarios u
        LEFT JOIN Carreras c ON u.carrera_id = c.carrera_id
        WHERE u.rol = 'ALUMNO'
    """
    params = []
    if busqueda:
        query += " AND (u.dni LIKE ? OR u.nombres LIKE ? OR u.apellidos LIKE ?)"
        params.extend([f"%{busqueda}%", f"%{busqueda}%", f"%{busqueda}%"])
    if carrera_filtro and carrera_filtro.isdigit():
        query += " AND u.carrera_id = ?"
        params.append(int(carrera_filtro))

    query += " ORDER BY COALESCE(c.codigo, ''), u.ciclo ASC, u.apellidos ASC, u.nombres ASC"
    cursor.execute(query, params)
    filas = cursor.fetchall()
    conn.close()

    output = BytesIO()
    doc = SimpleDocTemplate(output, pagesize=letter, topMargin=36, bottomMargin=36, leftMargin=32, rightMargin=32)
    styles = getSampleStyleSheet()
    elementos = []

    elementos.append(Paragraph("<b>IESTP UTCUBAMBA — PADRÓN OFICIAL DE ESTUDIANTES</b>", styles['Title']))
    elementos.append(Paragraph(f"<b>Filtro:</b> {carrera_titulo} &nbsp;|&nbsp; <b>Total:</b> {len(filas)} &nbsp;|&nbsp; <b>Fecha:</b> {ahora_peru().strftime('%d/%m/%Y %H:%M')}", styles['Normal']))
    elementos.append(Spacer(1, 12))

    datos = [["N°", "DNI", "Apellidos y Nombres", "Carrera", "Ciclo", "Estado"]]
    estilos = [
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0F2B48')),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, 0), 9),
        ('ALIGN', (0, 0), (-1, 0), 'CENTER'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#CBD5E1')),
        ('FONTSIZE', (0, 1), (-1, -1), 8.5),
        ('TOPPADDING', (0, 0), (-1, -1), 5),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
    ]

    if not filas:
        datos.append(["-", "-", "No se encontraron estudiantes con el filtro seleccionado.", "-", "-", "-"])
    else:
        for idx, r in enumerate(filas, start=1):
            estado = r[5]
            datos.append([
                str(idx),
                str(r[0]),
                Paragraph(f"{r[1]} {r[2]}", styles['Normal']),
                str(r[3]),
                f"Ciclo {r[4]}",
                estado
            ])
            if idx % 2 == 0:
                estilos.append(('BACKGROUND', (0, idx), (-1, idx), colors.HexColor('#F8FAFC')))
            if estado == 'ACTIVO':
                estilos.append(('TEXTCOLOR', (-1, idx), (-1, idx), colors.HexColor('#166534')))
            else:
                estilos.append(('TEXTCOLOR', (-1, idx), (-1, idx), colors.HexColor('#991B1B')))

    tabla = Table(datos, colWidths=[28, 65, 240, 62, 55, 70])
    tabla.setStyle(TableStyle(estilos))
    elementos.append(tabla)

    doc.build(elementos)
    output.seek(0)
    nombre = f"Estudiantes_SIGEB_{ahora_peru().strftime('%Y%m%d_%H%M')}.pdf"

    return send_file(
        output,
        as_attachment=True,
        download_name=nombre,
        mimetype="application/pdf"
    )

@app.route('/admin/alumnos/crear', methods=['GET', 'POST'])
def crear_alumno():
    if request.method == 'GET':
        return redirect(url_for('listar_alumnos'))

    if not session.get('usuario') or session['usuario']['rol'] != 'ADMIN':
        return redirect(url_for('login'))

    dni = request.form.get('dni', '').strip()
    nombres = request.form.get('nombres', '').strip()
    apellidos = request.form.get('apellidos', '').strip()
    carrera_id = request.form.get('carrera_id', '').strip()
    ciclo = request.form.get('ciclo', '').strip()

    c_id = int(carrera_id) if carrera_id and carrera_id.isdigit() else None
    c_ciclo = parse_ciclo(ciclo)

    if not nombres or not apellidos:
        flash('Los nombres y apellidos del estudiante son obligatorios.', 'danger')
        return redirect(url_for('listar_alumnos'))

    if len(dni) != 8 or not dni.isdigit():
        flash('El DNI debe contener exactamente 8 dígitos numéricos.', 'danger')
        return redirect(url_for('listar_alumnos'))

    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("SELECT usuario_id FROM Usuarios WHERE dni = ?", (dni,))
    if cursor.fetchone():
        flash(f'El DNI {dni} ya se encuentra registrado en el padrón.', 'warning')
        conn.close()
        return redirect(url_for('listar_alumnos'))

    cursor.execute("""
        INSERT INTO Usuarios (dni, nombres, apellidos, password_hash, rol, carrera_id, ciclo, estado)
        VALUES (?, ?, ?, ?, 'ALUMNO', ?, ?, 'ACTIVO')
    """, (dni, nombres, apellidos, generate_password_hash(dni), c_id, c_ciclo))
    
    conn.commit()
    conn.close()

    flash(f'¡Estudiante {nombres} {apellidos} registrado exitosamente!', 'success')
    return redirect(url_for('listar_alumnos'))

@app.route('/admin/alumnos/importar', methods=['POST'])
def importar_alumnos():
    if not session.get('usuario') or session['usuario']['rol'] != 'ADMIN':
        return redirect(url_for('login'))

    archivo = request.files.get('archivo_excel')
    carrera_id = request.form.get('carrera_id', '').strip()
    ciclo = request.form.get('ciclo', '').strip()

    if not archivo or not archivo.filename.lower().endswith('.xlsx'):
        flash('Debe seleccionar un archivo Excel válido (.xlsx).', 'warning')
        return redirect(url_for('listar_alumnos'))

    c_id = int(carrera_id) if carrera_id and carrera_id.isdigit() else None
    c_ciclo = parse_ciclo(ciclo)
    if not c_id:
        flash('Debe seleccionar la carrera del aula.', 'warning')
        return redirect(url_for('listar_alumnos'))

    conn = get_connection()
    cursor = conn.cursor()

    try:
        wb = openpyxl.load_workbook(archivo, data_only=True)
        ws = wb.active

        cursor.execute("SELECT dni FROM Usuarios")
        existentes = {str(r[0]).strip() for r in cursor.fetchall()}

        nuevos = []
        omitidos = 0

        for fila in ws.iter_rows(values_only=True):
            if not fila or all(v is None for v in fila):
                continue

            dni_raw = fila[0]
            if isinstance(dni_raw, float):
                dni = str(int(dni_raw))
            else:
                dni = str(dni_raw or '').strip()

            # Salta encabezados (como "DNI") o filas sin DNI válido de 8 dígitos
            if not (len(dni) == 8 and dni.isdigit()):
                if dni.upper() not in ('DNI', 'NRO', 'N°', ''):
                    omitidos += 1
                continue

            if dni in existentes:
                omitidos += 1
                continue

            # Soporta 2 columnas (DNI | APELLIDOS Y NOMBRES) o 3 columnas (DNI | NOMBRES | APELLIDOS)
            col2 = str(fila[1] or '').strip() if len(fila) > 1 else ''
            col3 = str(fila[2] or '').strip() if len(fila) > 2 and fila[2] else ''

            if col3:
                nombres = col2.title()
                apellidos = col3.title()
            else:
                partes = col2.split()
                if len(partes) >= 3:
                    apellidos = " ".join(partes[:2]).title()
                    nombres = " ".join(partes[2:]).title()
                elif len(partes) == 2:
                    apellidos = partes[0].title()
                    nombres = partes[1].title()
                else:
                    omitidos += 1
                    continue

            existentes.add(dni)
            nuevos.append((dni, nombres, apellidos, generate_password_hash(dni), c_id, c_ciclo))

        if nuevos:
            cursor.executemany("""
                INSERT INTO Usuarios (dni, nombres, apellidos, password_hash, rol, carrera_id, ciclo, estado)
                VALUES (?, ?, ?, ?, 'ALUMNO', ?, ?, 'ACTIVO')
            """, nuevos)
            conn.commit()

        flash(f'¡Importación completada! {len(nuevos)} estudiante(s) registrado(s) y {omitidos} omitido(s) (duplicados o inválidos).', 'success' if nuevos else 'warning')
    except Exception:
        conn.rollback()
        flash('No se pudo leer el archivo Excel. Verifica que sea un .xlsx válido.', 'danger')
    finally:
        conn.close()

    return redirect(url_for('listar_alumnos'))

@app.route('/admin/alumnos/editar/<int:usuario_id>', methods=['POST'])
def editar_alumno(usuario_id):
    if not session.get('usuario') or session['usuario']['rol'] != 'ADMIN':
        return redirect(url_for('login'))

    nombres = request.form.get('nombres', '').strip()
    apellidos = request.form.get('apellidos', '').strip()
    carrera_id = request.form.get('carrera_id', '').strip()
    ciclo = request.form.get('ciclo', '').strip()
    estado = request.form.get('estado', 'ACTIVO')

    c_id = int(carrera_id) if carrera_id and carrera_id.isdigit() else None
    c_ciclo = parse_ciclo(ciclo)

    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("""
        UPDATE Usuarios 
        SET nombres = ?, apellidos = ?, carrera_id = ?, ciclo = ?, estado = ?
        WHERE usuario_id = ?
    """, (nombres, apellidos, c_id, c_ciclo, estado, usuario_id))

    conn.commit()
    conn.close()

    flash('Datos del estudiante actualizados correctamente.', 'success')
    return redirect(url_for('listar_alumnos'))

@app.route('/admin/alumnos/reset/<int:usuario_id>', methods=['POST'])
def reset_password_alumno(usuario_id):
    if not session.get('usuario') or session['usuario']['rol'] != 'ADMIN':
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT dni, nombres, apellidos FROM Usuarios WHERE usuario_id = ? AND rol = 'ALUMNO'",
        (usuario_id,)
    )
    fila = cursor.fetchone()
    if fila:
        dni = str(fila[0]).strip()
        cursor.execute(
            "UPDATE Usuarios SET password_hash = ? WHERE usuario_id = ?",
            (generate_password_hash(dni), usuario_id)
        )
        conn.commit()
        flash(f'Contraseña de {fila[1]} {fila[2]} restablecida a su DNI ({dni}).', 'success')
    conn.close()
    return redirect(url_for('listar_alumnos'))

@app.route('/admin/alumnos/eliminar/<int:usuario_id>', methods=['POST'])
def eliminar_alumno(usuario_id):
    if not session.get('usuario') or session['usuario']['rol'] != 'ADMIN':
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("SELECT COUNT(*) FROM Prestamos WHERE usuario_id = ?", (usuario_id,))
    tiene_prestamos = cursor.fetchone()[0]

    if tiene_prestamos > 0:
        cursor.execute("UPDATE Usuarios SET estado = 'INACTIVO' WHERE usuario_id = ?", (usuario_id,))
        conn.commit()
        flash('El estudiante registra historial de préstamos; fue desactivado para preservar auditoría.', 'warning')
    else:
        cursor.execute("DELETE FROM AccesosDigitales WHERE usuario_id = ?", (usuario_id,))
        cursor.execute("DELETE FROM Usuarios WHERE usuario_id = ?", (usuario_id,))
        conn.commit()
        flash('Estudiante eliminado definitivamente de la base de datos.', 'success')

    conn.close()
    return redirect(url_for('listar_alumnos'))

# -------------------------------------------------------------
# GESTIÓN DE LIBROS E INVENTARIO (Títulos, Copias, Estantes y Reparación)
# -------------------------------------------------------------
@app.route('/admin/libros', methods=['GET', 'POST'])
def listar_libros():
    if request.method == 'POST':
        return crear_libro()

    if not session.get('usuario') or session['usuario']['rol'] != 'ADMIN':
        flash('Acceso restringido para el administrador.', 'warning')
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("SELECT carrera_id, nombre, codigo FROM Carreras ORDER BY carrera_id")
    carreras = [dict(carrera_id=r[0], nombre=r[1], codigo=r[2]) for r in cursor.fetchall()]

    cursor.execute("""
        SELECT l.libro_id, l.titulo, l.autor, l.editorial, l.anio_publicacion, l.tipo_recurso, l.archivo_pdf_url,
               CAST(l.descripcion AS VARCHAR(MAX)) as descripcion,
               (SELECT COUNT(*) FROM Ejemplares e WHERE e.libro_id = l.libro_id AND e.estado_fisico != 'BAJA') as total_copias,
               (SELECT COUNT(*) FROM Ejemplares e WHERE e.libro_id = l.libro_id AND e.estado_fisico = 'DISPONIBLE') as disponibles,
               (SELECT TOP 1 e.ubicacion_estante FROM Ejemplares e WHERE e.libro_id = l.libro_id AND e.estado_fisico != 'BAJA') as estante_principal,
               l.portada_url
        FROM Libros l
        ORDER BY l.titulo ASC
    """)
    filas = cursor.fetchall()

    libros = []
    for f in filas:
        lid = f[0]
        cursor.execute("""
            SELECT c.codigo, c.carrera_id 
            FROM LibroCarrera lc 
            JOIN Carreras c ON lc.carrera_id = c.carrera_id 
            WHERE lc.libro_id = ?
        """, (lid,))
        rel = cursor.fetchall()
        carreras_codigos = [r[0] for r in rel]
        carreras_ids = [str(r[1]) for r in rel]

        # Obtener todas las copias físicas de este libro para poder editar su estante o código
        cursor.execute("""
            SELECT ejemplar_id, codigo_patrimonio, estado_fisico, ubicacion_estante
            FROM Ejemplares
            WHERE libro_id = ?
            ORDER BY codigo_patrimonio ASC
        """, (lid,))
        ejemplares_lista = [
            dict(ejemplar_id=e[0], codigo_patrimonio=e[1], estado_fisico=e[2], ubicacion_estante=e[3])
            for e in cursor.fetchall()
        ]

        libros.append({
            'libro_id': f[0], 'titulo': f[1], 'autor': f[2], 'editorial': f[3],
            'anio_publicacion': f[4], 'tipo_recurso': f[5], 'archivo_pdf_url': f[6],
            'descripcion': f[7], 'total_copias': f[8], 'disponibles': f[9],
            'estante_principal': f[10],
            'portada_url': f[11] if len(f) > 11 and f[11] else None,
            'carreras_codigos': carreras_codigos,
            'carreras_ids': carreras_ids, 'ejemplares_lista': ejemplares_lista
        })

    cursor.execute("""
        SELECT e.ejemplar_id, e.codigo_patrimonio, e.ubicacion_estante, l.titulo
        FROM Ejemplares e
        JOIN Libros l ON e.libro_id = l.libro_id
        WHERE e.estado_fisico = 'MANTENIMIENTO'
        ORDER BY l.titulo ASC
    """)
    en_mantenimiento = [
        dict(ejemplar_id=r[0], codigo_patrimonio=r[1], ubicacion_estante=r[2], titulo=r[3])
        for r in cursor.fetchall()
    ]

    conn.close()
    return render_template('libros.html', libros=libros, carreras=carreras, en_mantenimiento=en_mantenimiento)

@app.route('/admin/inventario/excel')
def exportar_inventario_excel():
    if not session.get('usuario') or session['usuario']['rol'] != 'ADMIN':
        flash('Acceso restringido para el administrador.', 'warning')
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT e.codigo_patrimonio, l.titulo, l.autor, COALESCE(l.editorial, '-'),
               COALESCE(CAST(l.anio_publicacion AS VARCHAR(10)), 'S/F'),
               l.tipo_recurso, e.ubicacion_estante, e.estado_fisico, l.libro_id
        FROM Ejemplares e
        JOIN Libros l ON e.libro_id = l.libro_id
        WHERE l.tipo_recurso IN ('FISICO', 'HIBRIDO')
        ORDER BY l.titulo ASC, e.codigo_patrimonio ASC
    """)
    filas = cursor.fetchall()

    carreras_map = {}
    cursor.execute("""
        SELECT lc.libro_id, c.codigo
        FROM LibroCarrera lc
        JOIN Carreras c ON lc.carrera_id = c.carrera_id
    """)
    for row_c in cursor.fetchall():
        carreras_map.setdefault(row_c[0], []).append(row_c[1])
    conn.close()

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Inventario Físico"

    header_fill = PatternFill(start_color="0F2B48", end_color="0F2B48", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)
    ok_fill = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")
    warn_fill = PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid")
    bad_fill = PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid")

    ws.append(["IESTP UTCUBAMBA — INVENTARIO DE LIBROS FÍSICOS E HÍBRIDOS (SIGEB)"])
    ws["A1"].font = Font(size=13, bold=True, color="0F2B48")
    ws.append([f"Generado el: {ahora_peru().strftime('%d/%m/%Y %H:%M')} (Hora Perú) | Total de ejemplares físicos: {len(filas)}"])
    ws.append([])

    encabezados = ["N°", "Código Patrimonial", "Título del Libro", "Autor", "Editorial", "Año", "Carreras", "Tipo", "Ubicación / Estante", "Estado"]
    ws.append(encabezados)
    for col in range(1, len(encabezados) + 1):
        c = ws.cell(row=4, column=col)
        c.fill = header_fill
        c.font = header_font
        c.alignment = Alignment(horizontal="center", vertical="center")

    for idx, r in enumerate(filas, start=1):
        cods = ", ".join(carreras_map.get(r[8], [])) or "-"
        estado = r[7]
        ws.append([idx, r[0], r[1], r[2], r[3], r[4], cods, r[5], r[6], estado])
        cell_est = ws.cell(row=ws.max_row, column=10)
        cell_est.alignment = Alignment(horizontal="center")
        if estado == 'DISPONIBLE':
            cell_est.fill = ok_fill
        elif estado in ('MANTENIMIENTO', 'PRESTADO'):
            cell_est.fill = warn_fill
        elif estado == 'BAJA':
            cell_est.fill = bad_fill

    for col_cells in ws.columns:
        max_len = max(len(str(cell.value or "")) for cell in col_cells)
        ws.column_dimensions[col_cells[0].column_letter].width = min(max_len + 4, 42)

    output = BytesIO()
    wb.save(output)
    output.seek(0)
    nombre = f"Inventario_Fisico_SIGEB_{ahora_peru().strftime('%Y%m%d_%H%M')}.xlsx"

    return send_file(
        output,
        as_attachment=True,
        download_name=nombre,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )

@app.route('/admin/inventario/pdf')
def exportar_inventario_pdf():
    if not session.get('usuario') or session['usuario']['rol'] != 'ADMIN':
        flash('Acceso restringido para el administrador.', 'warning')
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT e.codigo_patrimonio, l.titulo, l.autor,
               COALESCE(CAST(l.anio_publicacion AS VARCHAR(10)), 'S/F'),
               l.tipo_recurso, e.ubicacion_estante, e.estado_fisico, l.libro_id
        FROM Ejemplares e
        JOIN Libros l ON e.libro_id = l.libro_id
        WHERE l.tipo_recurso IN ('FISICO', 'HIBRIDO')
        ORDER BY l.titulo ASC, e.codigo_patrimonio ASC
    """)
    filas = cursor.fetchall()

    carreras_map = {}
    cursor.execute("""
        SELECT lc.libro_id, c.codigo
        FROM LibroCarrera lc
        JOIN Carreras c ON lc.carrera_id = c.carrera_id
    """)
    for row_c in cursor.fetchall():
        carreras_map.setdefault(row_c[0], []).append(row_c[1])
    conn.close()

    output = BytesIO()
    doc = SimpleDocTemplate(output, pagesize=landscape(letter), topMargin=34, bottomMargin=34, leftMargin=28, rightMargin=28)
    styles = getSampleStyleSheet()
    elementos = []

    elementos.append(Paragraph("<b>IESTP UTCUBAMBA — INVENTARIO DE LIBROS FÍSICOS E HÍBRIDOS</b>", styles['Title']))
    elementos.append(Paragraph(f"Generado el: {ahora_peru().strftime('%d/%m/%Y %H:%M')} (Hora Perú) &nbsp;|&nbsp; Total ejemplares: {len(filas)}", styles['Normal']))
    elementos.append(Spacer(1, 12))

    datos = [["N°", "Código", "Título del Libro", "Autor", "Año", "Carreras", "Tipo", "Estante", "Estado"]]
    estilos = [
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0F2B48')),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, 0), 8.5),
        ('ALIGN', (0, 0), (-1, 0), 'CENTER'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#CBD5E1')),
        ('FONTSIZE', (0, 1), (-1, -1), 8),
        ('TOPPADDING', (0, 0), (-1, -1), 5),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
    ]

    if not filas:
        datos.append(["-", "-", "No hay ejemplares físicos registrados.", "-", "-", "-", "-", "-", "-"])
    else:
        for idx, r in enumerate(filas, start=1):
            cods = ", ".join(carreras_map.get(r[7], [])) or "-"
            estado = r[6]
            datos.append([
                str(idx),
                str(r[0]),
                Paragraph(str(r[1]), styles['Normal']),
                Paragraph(str(r[2]), styles['Normal']),
                str(r[3]),
                cods,
                str(r[4]),
                str(r[5]),
                estado
            ])
            if idx % 2 == 0:
                estilos.append(('BACKGROUND', (0, idx), (-1, idx), colors.HexColor('#F8FAFC')))
            if estado == 'BAJA':
                estilos.append(('TEXTCOLOR', (-1, idx), (-1, idx), colors.HexColor('#991B1B')))
            elif estado == 'DISPONIBLE':
                estilos.append(('TEXTCOLOR', (-1, idx), (-1, idx), colors.HexColor('#166534')))

    tabla = Table(datos, colWidths=[24, 78, 195, 125, 34, 65, 52, 85, 76])
    tabla.setStyle(TableStyle(estilos))
    elementos.append(tabla)

    doc.build(elementos)
    output.seek(0)
    nombre = f"Inventario_Fisico_SIGEB_{ahora_peru().strftime('%Y%m%d_%H%M')}.pdf"

    return send_file(
        output,
        as_attachment=True,
        download_name=nombre,
        mimetype="application/pdf"
    )

@app.route('/admin/libros/crear', methods=['GET', 'POST'])
def crear_libro():
    if request.method == 'GET':
        return redirect(url_for('listar_libros'))
    if not session.get('usuario') or session['usuario']['rol'] != 'ADMIN':
        return redirect(url_for('login'))

    titulo = request.form.get('titulo', '').strip()
    autor = request.form.get('autor', '').strip()
    editorial = request.form.get('editorial', '').strip()
    anio_raw = request.form.get('anio_publicacion', '').strip()
    try:
        anio = int(anio_raw) if anio_raw else None
    except ValueError:
        flash('El año de publicación debe ser un número válido.', 'warning')
        return redirect(url_for('listar_libros'))
    tipo_recurso = request.form.get('tipo_recurso')
    pdf_subido = subir_archivo_nube(request.files.get('archivo_pdf_file'), 'pdfs')
    portada_subida = subir_archivo_nube(request.files.get('portada_file'), 'portadas')

    archivo_pdf = pdf_subido or request.form.get('archivo_pdf_url', '').strip() or None
    portada = portada_subida or request.form.get('portada_url', '').strip() or None
    if not portada:
        flash('La imagen de portada es obligatoria para registrar un libro.', 'warning')
        return redirect(url_for('listar_libros'))
    descripcion = request.form.get('descripcion', '').strip()
    carreras_seleccionadas = request.form.getlist('carreras')

    if not titulo or not autor:
        flash('El título y el autor son obligatorios.', 'danger')
        return redirect(url_for('listar_libros'))

    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("""
        INSERT INTO Libros (titulo, autor, editorial, anio_publicacion, tipo_recurso, archivo_pdf_url, descripcion, portada_url)
        OUTPUT INSERTED.libro_id
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (titulo, autor, editorial, anio, tipo_recurso, archivo_pdf, descripcion, portada))
    libro_id = cursor.fetchone()[0]

    for cid in carreras_seleccionadas:
        cursor.execute("INSERT INTO LibroCarrera (libro_id, carrera_id) VALUES (?, ?)", (libro_id, cid))

    conn.commit()
    conn.close()

    flash(f'¡Libro "{titulo}" registrado exitosamente en el catálogo!', 'success')
    return redirect(url_for('listar_libros'))

@app.route('/admin/libros/editar/<int:libro_id>', methods=['POST'])
def editar_libro(libro_id):
    if not session.get('usuario') or session['usuario']['rol'] != 'ADMIN':
        return redirect(url_for('login'))

    titulo = request.form.get('titulo', '').strip()
    autor = request.form.get('autor', '').strip()
    editorial = request.form.get('editorial', '').strip()
    anio_raw = request.form.get('anio_publicacion', '').strip()
    try:
        anio = int(anio_raw) if anio_raw else None
    except ValueError:
        flash('El año de publicación debe ser un número válido.', 'warning')
        return redirect(url_for('listar_libros'))
    tipo_recurso = request.form.get('tipo_recurso')
    pdf_subido = subir_archivo_nube(request.files.get('archivo_pdf_file'), 'pdfs')
    portada_subida = subir_archivo_nube(request.files.get('portada_file'), 'portadas')

    archivo_pdf = pdf_subido or request.form.get('archivo_pdf_url', '').strip() or None
    portada = portada_subida or request.form.get('portada_url', '').strip() or None
    descripcion = request.form.get('descripcion', '').strip()
    carreras_seleccionadas = request.form.getlist('carreras')

    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("""
        UPDATE Libros
        SET titulo = ?, autor = ?, editorial = ?, anio_publicacion = ?,
            tipo_recurso = ?, archivo_pdf_url = ?, descripcion = ?, portada_url = ?
        WHERE libro_id = ?
    """, (titulo, autor, editorial, anio, tipo_recurso, archivo_pdf, descripcion, portada, libro_id))

    cursor.execute("DELETE FROM LibroCarrera WHERE libro_id = ?", (libro_id,))
    for cid in carreras_seleccionadas:
        cursor.execute("INSERT INTO LibroCarrera (libro_id, carrera_id) VALUES (?, ?)", (libro_id, cid))

    conn.commit()
    conn.close()

    flash(f'¡Datos del libro "{titulo}" actualizados correctamente!', 'success')
    return redirect(url_for('listar_libros'))

@app.route('/admin/libros/ejemplares/<int:libro_id>', methods=['POST'])
def agregar_ejemplar(libro_id):
    if not session.get('usuario') or session['usuario']['rol'] != 'ADMIN':
        return redirect(url_for('login'))

    codigo = request.form.get('codigo_patrimonio', '').strip().upper()
    estante = request.form.get('ubicacion_estante', '').strip()
    estado = request.form.get('estado_fisico', 'DISPONIBLE')

    if not codigo:
        flash('El código patrimonial es obligatorio.', 'warning')
        return redirect(url_for('listar_libros'))

    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("SELECT ejemplar_id FROM Ejemplares WHERE codigo_patrimonio = ?", (codigo,))
    if cursor.fetchone():
        flash(f'El código patrimonial {codigo} ya existe en el inventario.', 'danger')
        conn.close()
        return redirect(url_for('listar_libros'))

    cursor.execute("""
        INSERT INTO Ejemplares (libro_id, codigo_patrimonio, estado_fisico, ubicacion_estante)
        VALUES (?, ?, ?, ?)
    """, (libro_id, codigo, estado, estante))

    conn.commit()
    conn.close()

    flash(f'¡Copia física [{codigo}] agregada en {estante}!', 'success')
    return redirect(url_for('listar_libros'))

@app.route('/admin/ejemplares/editar/<int:ejemplar_id>', methods=['POST'])
def editar_ejemplar(ejemplar_id):
    if not session.get('usuario') or session['usuario']['rol'] != 'ADMIN':
        return redirect(url_for('login'))

    codigo = request.form.get('codigo_patrimonio', '').strip().upper()
    estante = request.form.get('ubicacion_estante', '').strip()
    estado = request.form.get('estado_fisico', 'DISPONIBLE')

    conn = get_connection()
    cursor = conn.cursor()

    # Verificar que el código no esté repetido en otra copia distinta
    cursor.execute("SELECT ejemplar_id FROM Ejemplares WHERE codigo_patrimonio = ? AND ejemplar_id != ?", (codigo, ejemplar_id))
    if cursor.fetchone():
        flash(f'El código patrimonial {codigo} ya pertenece a otro ejemplar.', 'danger')
        conn.close()
        return redirect(url_for('listar_libros'))

    cursor.execute("""
        UPDATE Ejemplares
        SET codigo_patrimonio = ?, ubicacion_estante = ?, estado_fisico = ?
        WHERE ejemplar_id = ?
    """, (codigo, estante, estado, ejemplar_id))

    conn.commit()
    conn.close()

    flash(f'¡Copia [{codigo}] actualizada! Nueva ubicación: {estante}.', 'success')
    return redirect(url_for('listar_libros'))

@app.route('/admin/ejemplares/eliminar/<int:ejemplar_id>', methods=['POST'])
def eliminar_ejemplar(ejemplar_id):
    if not session.get('usuario') or session['usuario']['rol'] != 'ADMIN':
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("SELECT estado_fisico, codigo_patrimonio FROM Ejemplares WHERE ejemplar_id = ?", (ejemplar_id,))
    fila = cursor.fetchone()
    if fila:
        if fila[0] == 'PRESTADO':
            flash('No se puede eliminar una copia que se encuentra prestada actualmente.', 'danger')
        else:
            cursor.execute("SELECT COUNT(*) FROM Prestamos WHERE ejemplar_id = ?", (ejemplar_id,))
            tiene_historial = cursor.fetchone()[0]
            if tiene_historial > 0:
                cursor.execute("UPDATE Ejemplares SET estado_fisico = 'BAJA' WHERE ejemplar_id = ?", (ejemplar_id,))
                conn.commit()
                flash(f'Copia [{fila[1]}] dada de BAJA para conservar el historial de préstamos.', 'warning')
            else:
                cursor.execute("DELETE FROM Ejemplares WHERE ejemplar_id = ?", (ejemplar_id,))
                conn.commit()
                flash(f'Copia física [{fila[1]}] eliminada del inventario.', 'info')

    conn.close()
    return redirect(url_for('listar_libros'))

@app.route('/admin/ejemplares/estado/<int:ejemplar_id>', methods=['POST'])
def cambiar_estado_ejemplar(ejemplar_id):
    if not session.get('usuario') or session['usuario']['rol'] != 'ADMIN':
        return redirect(url_for('login'))

    nuevo_estado = request.form.get('nuevo_estado', 'DISPONIBLE')

    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("UPDATE Ejemplares SET estado_fisico = ? WHERE ejemplar_id = ?", (nuevo_estado, ejemplar_id))
    conn.commit()
    conn.close()

    if nuevo_estado == 'DISPONIBLE':
        flash('¡Ejemplar reparado y reincorporado al catálogo como DISPONIBLE!', 'success')
    else:
        flash('Ejemplar dado de BAJA definitiva del inventario.', 'info')

    return redirect(url_for('listar_libros'))

@app.route('/admin/libros/eliminar/<int:libro_id>', methods=['POST'])
def eliminar_libro(libro_id):
    if not session.get('usuario') or session['usuario']['rol'] != 'ADMIN':
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("""
        SELECT COUNT(*) FROM Prestamos p
        JOIN Ejemplares e ON p.ejemplar_id = e.ejemplar_id
        WHERE e.libro_id = ? AND p.estado = 'ACTIVO'
    """, (libro_id,))
    prestamos_activos = cursor.fetchone()[0]

    if prestamos_activos > 0:
        flash('No se puede eliminar el libro: tiene copias prestadas actualmente en poder de alumnos.', 'danger')
    else:
        cursor.execute("""
            DELETE FROM Prestamos 
            WHERE ejemplar_id IN (SELECT ejemplar_id FROM Ejemplares WHERE libro_id = ?)
        """, (libro_id,))
        cursor.execute("DELETE FROM AccesosDigitales WHERE libro_id = ?", (libro_id,))
        cursor.execute("DELETE FROM Ejemplares WHERE libro_id = ?", (libro_id,))
        cursor.execute("DELETE FROM LibroCarrera WHERE libro_id = ?", (libro_id,))
        cursor.execute("DELETE FROM Libros WHERE libro_id = ?", (libro_id,))
        conn.commit()
        flash('Libro y todas sus copias eliminados limpiamente de la base de datos.', 'success')

    conn.close()
    return redirect(url_for('listar_libros'))

@app.errorhandler(404)
def pagina_no_encontrada(e):
    return """
    <div style="font-family:sans-serif;text-align:center;margin-top:80px;">
        <h2>404 — Página no encontrada</h2>
        <p>La ruta solicitada no existe en SIGEB.</p>
        <a href="/catalogo" target="_top" style="padding:10px 18px;background:#0f2b48;color:#fff;text-decoration:none;border-radius:6px;">Volver al Catálogo</a>
    </div>
    """, 404

@app.errorhandler(500)
def error_interno(e):
    flash('Ocurrió un error inesperado al procesar la solicitud. Por favor, intenta nuevamente.', 'danger')
    return redirect(url_for('index'))

if __name__ == '__main__':
    debug_mode = os.environ.get('FLASK_DEBUG', 'False').lower() == 'true'
    app.run(debug=debug_mode, port=5000)
