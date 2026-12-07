import os, csv, io, math, hmac, hashlib, secrets
from datetime import datetime
import streamlit as st
from sqlalchemy import create_engine, text, event
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

st.set_page_config(page_title='Student Academic Performance Monitor', page_icon='🎓', layout='wide')

PASSING_GRADE = 75.0
GRADE_WARNING_MARGIN = 5.0
ATTENDANCE_MIN = 80.0
ATTENDANCE_WARN = 90.0
QUIZ_WEIGHT = 0.40
EXAM_WEIGHT = 0.60
PBKDF2_ITERATIONS = 200_000
LEVEL_ORDER = {'HIGH': 0, 'MEDIUM': 1, 'LOW': 2, 'NO DATA': 3}


def get_database_url():
    url = os.getenv('DATABASE_URL', '').strip()
    if not url:
        try:
            url = str(st.secrets.get('DATABASE_URL', '')).strip()
        except Exception:
            url = ''
    return url


@st.cache_resource
def get_engine():
    url = get_database_url()
    if url:
        if url.startswith('postgres://'):
            url = url.replace('postgres://', 'postgresql+psycopg://', 1)
        elif url.startswith('postgresql://'):
            url = url.replace('postgresql://', 'postgresql+psycopg://', 1)
        return create_engine(url, pool_pre_ping=True, pool_recycle=300)
    engine = create_engine('sqlite:///student_monitor_local.db', connect_args={'check_same_thread': False})
    @event.listens_for(engine, 'connect')
    def enable_sqlite_foreign_keys(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute('PRAGMA foreign_keys=ON')
        cursor.close()
    return engine


def init_db():
    engine = get_engine()
    is_sqlite = engine.dialect.name == 'sqlite'
    id_type = 'INTEGER PRIMARY KEY AUTOINCREMENT' if is_sqlite else 'BIGSERIAL PRIMARY KEY'
    statements = [
        f'''CREATE TABLE IF NOT EXISTS users (
            user_id {id_type}, username TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL, salt TEXT NOT NULL, full_name TEXT NOT NULL)''',
        f'''CREATE TABLE IF NOT EXISTS subjects (
            subject_id {id_type}, user_id BIGINT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
            subject_name TEXT NOT NULL, instructor TEXT, UNIQUE(user_id, subject_name))''',
        f'''CREATE TABLE IF NOT EXISTS grades (
            grade_id {id_type}, subject_id BIGINT NOT NULL UNIQUE REFERENCES subjects(subject_id) ON DELETE CASCADE,
            quiz_score DOUBLE PRECISION, exam_score DOUBLE PRECISION, final_grade DOUBLE PRECISION)''',
        f'''CREATE TABLE IF NOT EXISTS attendance (
            attendance_id {id_type}, subject_id BIGINT NOT NULL UNIQUE REFERENCES subjects(subject_id) ON DELETE CASCADE,
            classes_attended INTEGER NOT NULL DEFAULT 0, total_classes INTEGER NOT NULL DEFAULT 0)''',
        f'''CREATE TABLE IF NOT EXISTS grading_components (
            component_id {id_type}, subject_id BIGINT NOT NULL REFERENCES subjects(subject_id) ON DELETE CASCADE,
            component_name TEXT NOT NULL, weight DOUBLE PRECISION NOT NULL CHECK(weight > 0 AND weight <= 100),
            UNIQUE(subject_id, component_name))''',
        f'''CREATE TABLE IF NOT EXISTS assessments (
            assessment_id {id_type}, component_id BIGINT NOT NULL REFERENCES grading_components(component_id) ON DELETE CASCADE,
            assessment_name TEXT NOT NULL, score DOUBLE PRECISION NOT NULL CHECK(score >= 0),
            max_score DOUBLE PRECISION NOT NULL CHECK(max_score > 0),
            UNIQUE(component_id, assessment_name))'''
    ]
    with engine.begin() as conn:
        if is_sqlite:
            conn.execute(text('PRAGMA foreign_keys = ON'))
        for statement in statements:
            conn.execute(text(statement))


def db_exec(sql, params=None, fetch=False, one=False):
    with get_engine().begin() as conn:
        result = conn.execute(text(sql), params or {})
        if fetch:
            rows = result.mappings().all()
            return (dict(rows[0]) if rows else None) if one else [dict(r) for r in rows]
        return result.lastrowid if get_engine().dialect.name == 'sqlite' else None


def parse_num(value, label, low=0, high=None, required=True):
    raw = '' if value is None else str(value).strip()
    if not raw:
        if required:
            raise ValueError(f'{label} is required.')
        return None
    try:
        number = float(raw)
    except (TypeError, ValueError):
        raise ValueError(f'{label} must be a number.')
    if not math.isfinite(number):
        raise ValueError(f'{label} must be a valid finite number.')
    if number < low:
        raise ValueError(f'{label} cannot be less than {low}.')
    if high is not None and number > high:
        raise ValueError(f'{label} cannot be more than {high}.')
    return number


def parse_whole(value, label):
    number = parse_num(value, label)
    if number != int(number):
        raise ValueError(f'{label} must be a whole number.')
    return int(number)


def compute_final_grade(quiz, exam):
    if quiz is None and exam is None: return None
    if quiz is None: return exam
    if exam is None: return quiz
    return quiz * QUIZ_WEIGHT + exam * EXAM_WEIGHT


def attendance_rate(attended, total):
    return None if not total else attended / total * 100.0


def assess_risk(final_grade, att_rate):
    if final_grade is None and att_rate is None:
        return {'level':'NO DATA','points':0,'reasons':['No grades or attendance recorded yet.'],'advice':['Enter records so the system can assess this subject.']}
    points, reasons, advice = 0, [], []
    if final_grade is not None:
        if final_grade < PASSING_GRADE:
            points += 3; reasons.append(f'Grade {final_grade:.1f} is below passing grade {PASSING_GRADE:g}.'); advice.append('Review lessons and consult your instructor.')
        elif final_grade < PASSING_GRADE + GRADE_WARNING_MARGIN:
            points += 1; reasons.append(f'Grade {final_grade:.1f} is close to passing.'); advice.append('Study ahead for the next exam.')
    if att_rate is not None:
        if att_rate < ATTENDANCE_MIN:
            points += 2; reasons.append(f'Attendance {att_rate:.1f}% is below {ATTENDANCE_MIN:g}%.'); advice.append('Attend upcoming classes regularly.')
        elif att_rate < ATTENDANCE_WARN:
            points += 1; reasons.append(f'Attendance {att_rate:.1f}% is below {ATTENDANCE_WARN:g}%.'); advice.append('Try to avoid further absences.')
    level = 'HIGH' if points >= 3 else 'MEDIUM' if points >= 1 else 'LOW'
    if level == 'LOW': reasons.append('All recorded indicators are in a safe range.')
    return {'level':level,'points':points,'reasons':reasons,'advice':advice}


def get_components(subject_id):
    return db_exec('SELECT component_id,component_name,weight FROM grading_components WHERE subject_id=:s ORDER BY component_id', {'s':subject_id}, fetch=True)


def get_component_assessments(component_id):
    return db_exec('SELECT assessment_id,assessment_name,score,max_score FROM assessments WHERE component_id=:c ORDER BY assessment_id', {'c':component_id}, fetch=True)


def component_average(component):
    name = component['component_name'].strip().casefold()
    if name in {'attendance', 'class attendance', 'attendance rate'}:
        row = db_exec('SELECT classes_attended,total_classes FROM attendance WHERE subject_id=:s', {'s':component['subject_id']}, fetch=True, one=True)
        if not row or not row['total_classes']:
            return None
        return float(row['classes_attended']) / float(row['total_classes']) * 100.0
    items = get_component_assessments(component['component_id'])
    if not items:
        return None
    # Every activity has equal influence inside its grading component.
    activity_percentages = [float(a['score']) / float(a['max_score']) * 100.0 for a in items]
    return sum(activity_percentages) / len(activity_percentages)


def calculate_subject_grade(subject_id):
    """Calculate a provisional standing from components that already have records.

    Each recorded activity is first converted to a percentage. Those percentages
    are averaged equally inside the component. Component weights are then
    normalized across components with records, so missing future work does not
    hide an early warning. The result is not an official final grade.
    """
    components = get_components(subject_id)
    if not components:
        return None, {
            'message': 'No grading components configured.',
            'breakdown': [], 'missing_components': [],
            'recorded_weight': 0.0, 'configured_weight': 0.0,
            'provisional': True
        }

    configured_weight = sum(float(c['weight']) for c in components)
    if configured_weight > 100.0001:
        return None, {
            'message': f'Configured grading weights exceed 100% ({configured_weight:.2f}%).',
            'breakdown': [], 'missing_components': [],
            'recorded_weight': 0.0, 'configured_weight': configured_weight,
            'provisional': True
        }

    weighted_total = 0.0
    recorded_weight = 0.0
    breakdown = []
    missing_components = []
    for component in components:
        component['subject_id'] = subject_id
        average = component_average(component)
        weight = float(component['weight'])
        if average is None:
            missing_components.append(component['component_name'])
            breakdown.append({
                'Component': component['component_name'],
                'Weight': weight,
                'Average': None,
                'Weighted contribution': None,
                'Status': 'No records yet'
            })
            continue
        weighted_total += average * weight
        recorded_weight += weight
        breakdown.append({
            'Component': component['component_name'],
            'Weight': weight,
            'Average': average,
            'Weighted contribution': average * weight / 100,
            'Status': 'Recorded'
        })

    provisional = bool(missing_components) or not math.isclose(configured_weight, 100.0, abs_tol=0.01)
    details = {
        'message': '',
        'breakdown': breakdown,
        'missing_components': missing_components,
        'recorded_weight': recorded_weight,
        'configured_weight': configured_weight,
        'provisional': provisional
    }
    if recorded_weight == 0:
        details['message'] = 'No grade activities or attendance records have been entered yet.'
        return None, details

    # Normalize by only the weights of components that currently have records.
    current_standing = weighted_total / recorded_weight
    return current_standing, details


def get_summaries(uid):
    rows = db_exec('''SELECT s.subject_id,s.subject_name,s.instructor,g.quiz_score,g.exam_score,g.final_grade,
        a.classes_attended,a.total_classes
        FROM subjects s LEFT JOIN grades g ON g.subject_id=s.subject_id
        LEFT JOIN attendance a ON a.subject_id=s.subject_id WHERE s.user_id=:uid ORDER BY s.subject_name''', {'uid':uid}, fetch=True)
    for row in rows:
        row['attendance_rate'] = attendance_rate(row.get('classes_attended') or 0, row.get('total_classes') or 0)
        calculated, grade_details = calculate_subject_grade(row['subject_id'])
        row['final_grade'] = calculated
        row['missing_components'] = grade_details['missing_components']
        row['recorded_component_weight'] = grade_details['recorded_weight']
        row['configured_component_weight'] = grade_details['configured_weight']
        row['grade_provisional'] = grade_details['provisional']
        if calculated is None:
            row['grade_status'] = 'NO GRADE RECORDS'
            row['grade_note'] = grade_details['message']
        else:
            outlook = 'ON TRACK' if calculated >= PASSING_GRADE else 'AT RISK'
            row['grade_status'] = f'PROVISIONAL — {outlook}' if grade_details['provisional'] else outlook
            row['grade_note'] = (
                f'Current standing: {calculated:.2f}%, calculated from '
                f'{grade_details["recorded_weight"]:.2f}% of configured component weights.'
            )
            if row['missing_components']:
                row['grade_note'] += ' No records yet for: ' + ', '.join(row['missing_components']) + '.'
            if not math.isclose(grade_details['configured_weight'], 100.0, abs_tol=0.01):
                row['grade_note'] += f' Configured component weights currently total {grade_details["configured_weight"]:.2f}%, not 100%.'
        row.update(assess_risk(row.get('final_grade'), row['attendance_rate']))
        if row['level'] == 'LOW':
            row['reason_summary'] = ('No grade activities have been recorded yet; attendance is within the safe range.' if row.get('final_grade') is None else 'All recorded risk indicators are currently in a safe range.')
        else:
            row['reason_summary'] = ' '.join(row['reasons'])
    return sorted(rows, key=lambda r:(LEVEL_ORDER[r['level']], r['subject_name'].lower()))


def fmt(value, suffix=''):
    return '-' if value is None else f'{value:.1f}{suffix}'


def hash_password(password, salt):
    return hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, PBKDF2_ITERATIONS).hex()


def register(username, password, full_name):
    username, full_name = username.strip(), full_name.strip()
    if not full_name: raise ValueError('Full name is required.')
    if len(username) < 3: raise ValueError('Username must be at least 3 characters.')
    if len(username) > 50: raise ValueError('Username must be 50 characters or fewer.')
    if len(password) < 6: raise ValueError('Password must be at least 6 characters.')
    salt = secrets.token_bytes(16)
    try:
        with get_engine().begin() as conn:
            conn.execute(text('INSERT INTO users(username,password_hash,salt,full_name) VALUES(:u,:p,:s,:n)'),
                         {'u':username,'p':hash_password(password,salt),'s':salt.hex(),'n':full_name})
    except IntegrityError:
        raise ValueError('That username is already taken.')


def authenticate(username, password):
    row = db_exec('SELECT * FROM users WHERE username=:u', {'u':username.strip()}, fetch=True, one=True)
    if not row: return None
    try:
        attempt = hash_password(password, bytes.fromhex(row['salt']))
    except (ValueError, TypeError):
        return None
    return row if hmac.compare_digest(attempt, row['password_hash']) else None


def user_subjects(uid):
    return db_exec('SELECT subject_id,subject_name,instructor FROM subjects WHERE user_id=:u ORDER BY subject_name', {'u':uid}, fetch=True)


def require_subject(subject_id, uid):
    row = db_exec('SELECT subject_id FROM subjects WHERE subject_id=:sid AND user_id=:uid', {'sid':subject_id,'uid':uid}, fetch=True, one=True)
    if not row: raise ValueError('That subject is not available in your account. Refresh and try again.')


def login_ui():
    st.title('🎓 Student Academic Performance Monitoring System')
    st.write('Sign in to monitor grades, attendance, and early-warning indicators.')
    tab1, tab2 = st.tabs(['Login', 'Create account'])
    with tab1:
        with st.form('login_form'):
            username = st.text_input('Username', max_chars=50)
            password = st.text_input('Password', type='password')
            submitted = st.form_submit_button('Login', type='primary')
        if submitted:
            if not username.strip() or not password:
                st.error('Enter both username and password.')
            else:
                try:
                    user = authenticate(username, password)
                    if user:
                        st.session_state.user = user
                        st.rerun()
                    st.error('Incorrect username or password.')
                except SQLAlchemyError:
                    st.error('The database could not complete the login. Check the database setup and try again.')
    with tab2:
        with st.form('register_form'):
            full_name = st.text_input('Full name', max_chars=120)
            new_username = st.text_input('Choose username', max_chars=50)
            new_password = st.text_input('Choose password (at least 6 characters)', type='password')
            confirm = st.text_input('Confirm password', type='password')
            submitted = st.form_submit_button('Create account')
        if submitted:
            if new_password != confirm:
                st.error('Passwords do not match.')
            else:
                try:
                    register(new_username, new_password, full_name)
                    st.success('Account created. You can now log in.')
                except ValueError as e: st.error(str(e))
                except SQLAlchemyError: st.error('Could not create the account because of a database problem. Please try again.')


def main_app(user):
    st.title('Student Academic Performance Monitoring System')
    st.caption(f"Signed in as {user['full_name']} · Your records are private to your account")
    with st.sidebar:
        st.subheader('Navigation')
        page = st.radio('Go to', ['Dashboard','Subjects','Grades','Attendance','Risk Assessment','Warning Alerts','Reports'])
        if st.button('Logout', use_container_width=True):
            st.session_state.pop('user', None); st.rerun()

    try:
        summaries = get_summaries(user['user_id'])
        subjects = user_subjects(user['user_id'])
        subject_options = {s['subject_name']:s['subject_id'] for s in subjects}
        if page == 'Dashboard':
            st.subheader(f"Welcome, {user['full_name']}!")
            grades = [s['final_grade'] for s in summaries if s['final_grade'] is not None]
            counts = {level:sum(s['level']==level for s in summaries) for level in LEVEL_ORDER}
            c1,c2,c3,c4 = st.columns(4)
            c1.metric('Subjects',len(summaries)); c2.metric('Average current standing',fmt(sum(grades)/len(grades),'%') if grades else '-')
            c3.metric('High risk',counts['HIGH']); c4.metric('Medium risk',counts['MEDIUM'])
            st.subheader('Subject overview')
            if summaries:
                st.dataframe([{'Subject':s['subject_name'],'Instructor':s['instructor'] or '-','Current standing':fmt(s['final_grade'],'%'),'Grade outlook':s['grade_status'],'Missing components':', '.join(s['missing_components']) or '-','Attendance':fmt(s['attendance_rate'],'%'),'Risk':s['level']} for s in summaries], use_container_width=True, hide_index=True)
            else: st.info('No subjects yet. Add your first subject in the Subjects page.')
        elif page == 'Subjects':
            st.subheader('Manage subjects and grading systems')
            with st.form('add_subject'):
                name=st.text_input('Subject name'); instructor=st.text_input('Instructor (optional)')
                add=st.form_submit_button('Add subject',type='primary')
            if add:
                if not name.strip(): st.error('Subject name is required.')
                else:
                    try:
                        with get_engine().begin() as conn:
                            if get_engine().dialect.name!='sqlite':
                                res=conn.execute(text('INSERT INTO subjects(user_id,subject_name,instructor) VALUES(:u,:n,:i) RETURNING subject_id'), {'u':user['user_id'],'n':name.strip(),'i':instructor.strip()})
                                sid=res.scalar_one()
                            else:
                                res=conn.execute(text('INSERT INTO subjects(user_id,subject_name,instructor) VALUES(:u,:n,:i)'), {'u':user['user_id'],'n':name.strip(),'i':instructor.strip()})
                                sid=res.lastrowid
                            conn.execute(text('INSERT INTO grades(subject_id) VALUES(:s)'),{'s':sid})
                            conn.execute(text('INSERT INTO attendance(subject_id) VALUES(:s)'),{'s':sid})
                        st.success('Subject added. Configure its grading components below.'); st.rerun()
                    except IntegrityError: st.error('You already have a subject with that name.')
            if subjects:
                st.dataframe([{'Subject':s['subject_name'],'Instructor':s['instructor'] or ''} for s in subjects],use_container_width=True,hide_index=True)
                selected=st.selectbox('Select subject to configure or update',list(subject_options),key='subject_config_select')
                sid=subject_options[selected]; current=next(s for s in subjects if s['subject_id']==sid)
                with st.form('edit_subject'):
                    new_name=st.text_input('Subject name',value=current['subject_name']); new_inst=st.text_input('Instructor',value=current['instructor'] or '')
                    b1,b2=st.columns(2); update=b1.form_submit_button('Update subject'); delete=b2.form_submit_button('Delete subject')
                if update:
                    if not new_name.strip(): st.error('Subject name is required.')
                    else:
                        try:
                            db_exec('UPDATE subjects SET subject_name=:n,instructor=:i WHERE subject_id=:s AND user_id=:u',{'n':new_name.strip(),'i':new_inst.strip(),'s':sid,'u':user['user_id']}); st.success('Subject updated.'); st.rerun()
                        except IntegrityError: st.error('A subject with that name already exists.')
                if delete: st.session_state.confirm_delete_subject=sid
                if st.session_state.get('confirm_delete_subject')==sid:
                    st.warning('Deleting this subject also deletes its grading components, assessments, grades, and attendance.')
                    c1,c2=st.columns(2)
                    if c1.button('Confirm delete',type='primary'):
                        require_subject(sid,user['user_id']); db_exec('DELETE FROM subjects WHERE subject_id=:s AND user_id=:u',{'s':sid,'u':user['user_id']}); st.session_state.pop('confirm_delete_subject',None); st.success('Subject deleted.'); st.rerun()
                    if c2.button('Cancel delete'): st.session_state.pop('confirm_delete_subject',None); st.rerun()

                st.divider()
                st.markdown(f'#### Grading components — {selected}')
                st.caption('Create the grading categories used by this subject. Examples: Quizzes, Activities, Attendance, Laboratory, Midterm Exam, Final Project. All component weights must add up to exactly 100%.')
                components=get_components(sid)
                total_weight=sum(float(c['weight']) for c in components)
                st.metric('Configured grading weight',f'{total_weight:.2f}%')
                with st.form('add_component'):
                    component_name=st.text_input('Component name',placeholder='e.g. Laboratory Activities')
                    component_weight=st.text_input('Weight (%)',placeholder='e.g. 25')
                    add_component=st.form_submit_button('Add grading component',type='primary')
                if add_component:
                    try:
                        cname=component_name.strip()
                        if not cname: raise ValueError('Component name is required.')
                        weight=parse_num(component_weight,'Weight',0.01,100)
                        if total_weight+weight>100.0001: raise ValueError(f'Total grading weight cannot exceed 100%. Remaining: {100-total_weight:.2f}%.')
                        db_exec('INSERT INTO grading_components(subject_id,component_name,weight) VALUES(:s,:n,:w)',{'s':sid,'n':cname,'w':weight})
                        st.success('Grading component added.'); st.rerun()
                    except ValueError as e: st.error(str(e))
                    except IntegrityError: st.error('A component with that name already exists in this subject.')
                if components:
                    st.dataframe([{'Component':c['component_name'],'Weight':f"{float(c['weight']):.2f}%",'Recorded items':len(get_component_assessments(c['component_id']))} for c in components],use_container_width=True,hide_index=True)
                    labels={f"{c['component_name']} ({float(c['weight']):g}%)":c['component_id'] for c in components}
                    chosen_label=st.selectbox('Select component to edit or delete',list(labels),key='component_edit_select')
                    chosen_id=labels[chosen_label]; chosen=next(c for c in components if c['component_id']==chosen_id)
                    with st.form('edit_component'):
                        edited_name=st.text_input('Component name',value=chosen['component_name'])
                        edited_weight=st.text_input('Weight (%)',value=str(chosen['weight']))
                        ec1,ec2=st.columns(2); update_component=ec1.form_submit_button('Update component'); delete_component=ec2.form_submit_button('Delete component')
                    if update_component:
                        try:
                            en=edited_name.strip()
                            if not en: raise ValueError('Component name is required.')
                            ew=parse_num(edited_weight,'Weight',0.01,100)
                            other_total=total_weight-float(chosen['weight'])
                            if other_total+ew>100.0001: raise ValueError(f'Total grading weight cannot exceed 100%. Maximum for this component: {100-other_total:.2f}%.')
                            db_exec('UPDATE grading_components SET component_name=:n,weight=:w WHERE component_id=:c AND subject_id=:s',{'n':en,'w':ew,'c':chosen_id,'s':sid})
                            st.success('Component updated.'); st.rerun()
                        except ValueError as e: st.error(str(e))
                        except IntegrityError: st.error('A component with that name already exists.')
                    if delete_component:
                        db_exec('DELETE FROM grading_components WHERE component_id=:c AND subject_id=:s',{'c':chosen_id,'s':sid}); st.success('Component and its assessment records deleted.'); st.rerun()
                    if not math.isclose(total_weight,100.0,abs_tol=0.01): st.warning(f'Your weights currently total {total_weight:.2f}%. Adjust them until they equal 100%.')
                    else: st.success('Your grading weights total 100%.')
        elif page == 'Grades':
            st.subheader('Manage grades by subject and grading component')
            st.caption('Each subject has its own grading formula. Every recorded activity counts equally within its component, then each component is weighted according to the subject grading system. Current standing uses the records already entered.')
            if not subjects: st.info('Add a subject first.')
            else:
                selected=st.selectbox('Subject',list(subject_options),key='grade_subject'); sid=subject_options[selected]; require_subject(sid,user['user_id'])
                components=get_components(sid)
                if not components:
                    st.warning('This subject has no grading components yet. Go to Subjects and configure its grading system first.')
                else:
                    weight_total=sum(float(c['weight']) for c in components)
                    if not math.isclose(weight_total,100.0,abs_tol=0.01): st.warning(f'Grading component weights currently total {weight_total:.2f}%. They must total 100% before a final grade can be calculated.')
                    component_labels={f"{c['component_name']} — {float(c['weight']):g}%":c['component_id'] for c in components}
                    chosen=st.selectbox('Grading component',list(component_labels),key='grade_component_select')
                    cid=component_labels[chosen]
                    selected_component=next(c for c in components if c['component_id']==cid)
                    is_attendance_component=selected_component['component_name'].strip().casefold() in {'attendance','class attendance','attendance rate'}
                    if is_attendance_component:
                        att_row=db_exec('SELECT classes_attended,total_classes FROM attendance WHERE subject_id=:s',{'s':sid},fetch=True,one=True)
                        if att_row and att_row['total_classes']:
                            st.info(f"Attendance is calculated automatically from the Attendance page: {att_row['classes_attended']} / {att_row['total_classes']} classes ({att_row['classes_attended']/att_row['total_classes']*100:.2f}%).")
                        else:
                            st.info('This component uses the Attendance page automatically. Enter classes attended and total classes there.')
                    else:
                        with st.form('add_assessment'):
                            assessment_name=st.text_input('Activity / assessment name',placeholder='e.g. Quiz 1, Final Project, Laboratory 1')
                            score=st.text_input('Score earned',placeholder='e.g. 45')
                            maximum=st.text_input('Maximum possible score',value='100')
                            add_assessment=st.form_submit_button('Save assessment',type='primary')
                        if add_assessment:
                            try:
                                an=assessment_name.strip()
                                if not an: raise ValueError('Assessment name is required.')
                                sc=parse_num(score,'Score earned',0)
                                mx=parse_num(maximum,'Maximum possible score',0.000001)
                                if sc>mx: raise ValueError('Score earned cannot exceed the maximum possible score.')
                                db_exec('INSERT INTO assessments(component_id,assessment_name,score,max_score) VALUES(:c,:n,:v,:m)',{'c':cid,'n':an,'v':sc,'m':mx})
                                st.success('Assessment saved.'); st.rerun()
                            except ValueError as e: st.error(str(e))
                            except IntegrityError: st.error('An assessment with that name already exists in this component.')
                    records=get_component_assessments(cid)
                    if records:
                        st.dataframe([{'Assessment':a['assessment_name'],'Score':a['score'],'Maximum':a['max_score'],'Percentage':round(float(a['score'])/float(a['max_score'])*100,2)} for a in records],use_container_width=True,hide_index=True)
                        assessment_labels={f"{a['assessment_name']} (ID {a['assessment_id']})":a['assessment_id'] for a in records}
                        selected_record=st.selectbox('Select assessment to edit or delete',list(assessment_labels),key='assessment_edit_select')
                        aid=assessment_labels[selected_record]; ar=next(a for a in records if a['assessment_id']==aid)
                        with st.form('edit_assessment'):
                            ename=st.text_input('Assessment name',value=ar['assessment_name']); esc=st.text_input('Score earned',value=str(ar['score'])); emx=st.text_input('Maximum possible score',value=str(ar['max_score']))
                            u1,u2=st.columns(2); update_assessment=u1.form_submit_button('Update assessment'); delete_assessment=u2.form_submit_button('Delete assessment')
                        if update_assessment:
                            try:
                                n=ename.strip()
                                if not n: raise ValueError('Assessment name is required.')
                                v=parse_num(esc,'Score earned',0); m=parse_num(emx,'Maximum possible score',0.000001)
                                if v>m: raise ValueError('Score earned cannot exceed the maximum possible score.')
                                db_exec('UPDATE assessments SET assessment_name=:n,score=:v,max_score=:m WHERE assessment_id=:a AND component_id=:c',{'n':n,'v':v,'m':m,'a':aid,'c':cid}); st.success('Assessment updated.'); st.rerun()
                            except ValueError as e: st.error(str(e))
                            except IntegrityError: st.error('An assessment with that name already exists.')
                        if delete_assessment:
                            db_exec('DELETE FROM assessments WHERE assessment_id=:a AND component_id=:c',{'a':aid,'c':cid}); st.success('Assessment deleted.'); st.rerun()
                    else: st.info('No assessments recorded for this component yet.')
                    st.divider()
                    st.markdown('#### Subject grade breakdown')
                    breakdown=[]
                    for comp in components:
                        comp['subject_id']=sid
                        avg=component_average(comp)
                        breakdown.append({'Component':comp['component_name'],'Weight':f"{float(comp['weight']):.2f}%",'Average':f'{avg:.2f}%' if avg is not None else 'Not recorded','Weighted contribution':f'{avg*float(comp["weight"])/100:.2f}' if avg is not None else '-'})
                    st.dataframe(breakdown,use_container_width=True,hide_index=True)
                    final_grade, grade_details=calculate_subject_grade(sid)
                    if final_grade is None:
                        st.info(grade_details['message'])
                    else:
                        outlook = 'ON TRACK' if final_grade >= PASSING_GRADE else 'AT RISK'
                        label = f'{selected} — Provisional current standing' if grade_details['provisional'] else f'{selected} — Current standing'
                        st.metric(label, f'{final_grade:.2f}%')
                        if grade_details['missing_components']:
                            st.warning('No records yet for these components: ' + ', '.join(grade_details['missing_components']) + '. The current standing uses only components with records.')
                        if not math.isclose(grade_details['configured_weight'], 100.0, abs_tol=0.01):
                            st.warning(f"Configured component weights currently total {grade_details['configured_weight']:.2f}%. Complete the grading setup so the total equals 100%.")
                        st.caption(f'Current grade outlook: {outlook}. This is a provisional estimate based on recorded work, not an official final grade.')
            st.dataframe([{'Subject':s['subject_name'],'Current standing':fmt(s['final_grade'],'%'),'Grade outlook':s['grade_status'],'Missing components':', '.join(s['missing_components']) or '-'} for s in summaries],use_container_width=True,hide_index=True)
        elif page == 'Attendance':
            st.subheader('Manage attendance')
            if not subjects: st.info('Add a subject first.')
            else:
                selected=st.selectbox('Subject',list(subject_options),key='att_subject'); sid=subject_options[selected]; row=next(s for s in summaries if s['subject_id']==sid)
                with st.form('attendance_form'):
                    attended=st.text_input('Classes attended',value=str(row['classes_attended'] or 0)); total=st.text_input('Total classes held',value=str(row['total_classes'] or 0))
                    save=st.form_submit_button('Save attendance',type='primary')
                if save:
                    try:
                        a=parse_whole(attended,'Classes attended'); t=parse_whole(total,'Total classes')
                        if a>t: raise ValueError('Classes attended cannot be more than total classes.')
                        require_subject(sid,user['user_id']); db_exec('UPDATE attendance SET classes_attended=:a,total_classes=:t WHERE subject_id=:s',{'a':a,'t':t,'s':sid}); st.success('Attendance saved.'); st.rerun()
                    except ValueError as e: st.error(str(e))
            st.dataframe([{'Subject':s['subject_name'],'Attended':s['classes_attended'],'Total':s['total_classes'],'Attendance rate':fmt(s['attendance_rate'],'%')} for s in summaries],use_container_width=True,hide_index=True)
        elif page == 'Risk Assessment':
            st.subheader('Risk assessment')
            st.caption("Risk indicators use your current standing from recorded activities and your recorded attendance. Activities within each grading component are averaged equally; component weights are then applied. Missing future activities do not block an early warning.")
            if summaries:
                st.dataframe([{'Subject':s['subject_name'],'Current standing':fmt(s['final_grade'],'%'),'Grade outlook':s['grade_status'],'Missing components':', '.join(s['missing_components']) or '-','Attendance':fmt(s['attendance_rate'],'%'),'Risk level':s['level'],'Risk points':s['points'],'Risk explanation':s['reason_summary']} for s in summaries],use_container_width=True,hide_index=True)
                no_grade_records = [s for s in summaries if s['final_grade'] is None]
                if no_grade_records:
                    with st.expander('Subjects with no grade activities recorded yet'):
                        for subject in no_grade_records:
                            st.write(f"**{subject['subject_name']}:** {subject['grade_note']} Risk assessment still uses any attendance records available.")
            else: st.info('Add subjects and records to see risk assessments.')
        elif page == 'Warning Alerts':
            st.subheader('Warning alerts')
            alerts=[s for s in summaries if s['level'] in ('HIGH','MEDIUM')]
            if not alerts: st.success('No warnings. None of your subjects are currently at risk.')
            for s in alerts:
                with st.expander(f"{s['level']} RISK — {s['subject_name']}",expanded=True):
                    if s['final_grade'] is not None:
                        st.write(f"Current standing: **{s['final_grade']:.2f}%** ({s['grade_status']})")
                    if s['missing_components']:
                        st.caption('Components still without records: ' + ', '.join(s['missing_components']))
                    for reason in s['reasons']: st.write('• '+reason)
                    for advice in s['advice']: st.info(advice)
        elif page == 'Reports':
            st.subheader('Academic progress report')
            lines=['STUDENT ACADEMIC PERFORMANCE REPORT','='*60,f"Student: {user['full_name']}",f"Generated: {datetime.now():%B %d, %Y %I:%M %p}",f'Passing grade used: {PASSING_GRADE:g}','='*60]
            if not summaries: lines.append('No subjects have been added yet.')
            for s in summaries:
                lines += ['',s['subject_name']+(f" (Instructor: {s['instructor']})" if s['instructor'] else ''),f"Current standing: {fmt(s['final_grade'],'%')} | Grade outlook: {s['grade_status']}",f"Missing components: {', '.join(s['missing_components']) if s['missing_components'] else 'None'}",f"Attendance: {s['classes_attended'] or 0}/{s['total_classes'] or 0} ({fmt(s['attendance_rate'],'%')})",f"RISK LEVEL: {s['level']}"]
                lines += ['  - '+reason for reason in s['reasons']]
            report='\n'.join(lines)
            st.text_area('Report preview',report,height=380)
            st.download_button('Download report (.txt)',report,file_name='academic_report.txt',mime='text/plain')
            output=io.StringIO(); writer=csv.writer(output); writer.writerow(['Subject','Instructor','Current standing','Grade outlook','Missing components','Classes attended','Total classes','Attendance rate','Risk level'])
            for s in summaries: writer.writerow([s['subject_name'],s['instructor'],s['final_grade'],s['grade_status'],', '.join(s['missing_components']),s['classes_attended'],s['total_classes'],s['attendance_rate'],s['level']])
            st.download_button('Export report (.csv)',output.getvalue(),file_name='academic_report.csv',mime='text/csv')
    except ValueError as e:
        st.error(str(e))
    except SQLAlchemyError:
        st.error('A database operation failed. Your input was not confirmed as saved. Check your connection and try again.')
    except Exception:
        st.error('Something unexpected happened. Refresh the page and try again. If it continues, contact the system administrator.')


try:
    init_db()
    if 'user' not in st.session_state:
        login_ui()
    else:
        main_app(st.session_state.user)
except Exception:
    st.error('The application could not connect to or initialize its database. For local use, check that this folder is writable. For deployment, configure DATABASE_URL in Streamlit secrets.')
    st.info('No data was intentionally deleted. Check the database configuration before retrying.')
