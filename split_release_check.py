"""Product-specific, offline probes. Never touch the user's data or login."""
import json
import sys
import tempfile
from pathlib import Path
from app_profile import PROFILE
from framework import api
from runtime import MomoRuntime
from model import make_task
from typedefine.TypeDefine import APP_VERSION
from update_channel import APP_ID, EVALUATOR

def check_persisted_text(path):
    title='隔离持久化检查 · 中文与符号 🌀'
    for reopening in (False,True):
        runtime=MomoRuntime(path,auto_tick=False,profile=PROFILE).start()
        try:
            if not reopening:
                runtime.tasks.clear_samples()
                task=make_task(title,PROFILE.categories[0]);task_id=task['id'];runtime.tasks.add(task)
                runtime.updates.configure(False)
                if runtime.profile.work:
                    runtime.evaluation_service.state.update(name=title,department='离线验证')
                    runtime.evaluation_service._write()
            else:
                assert runtime.tasks.get(task_id)['title']==title
                assert runtime.updates.snapshot()['enabled'] is False
                if runtime.profile.work:assert runtime.evaluation.snapshot()['config']['name']==title
        finally:runtime.close(apply_update=False)


def run_checks(app,window_factory,graph_port=None):
    if sys.platform=='win32' and getattr(sys,'frozen',False):
        assert sys.flags.utf8_mode==1,'Windows frozen runtime must enable UTF-8 before Python starts'
    if PROFILE.key=='combined':
        from release_check import run_checks as legacy
        return legacy(app,window_factory,graph_port)
    with tempfile.TemporaryDirectory(prefix=PROFILE.slug+'-self-test-') as directory:
        check_persisted_text(Path(directory)/'persisted-state/tasks.json')
        runtime=MomoRuntime(Path(directory)/'tasks.json',auto_tick=False,profile=PROFILE,graph_port=graph_port).start()
        window=reader=evaluation_panel=None
        manager_checks=[]
        try:
            runtime.tasks.clear_samples()
            task=make_task('隔离离线检查',PROFILE.categories[0]); runtime.tasks.add(task)
            child=make_task('步骤验证',PROFILE.categories[0]); runtime.tasks.add(child)
            runtime.tasks.merge(child['id'],task['id']); runtime.tasks.undo_structure(runtime.tasks.undo_state()['id'])
            window=window_factory(runtime); window.show(); app.processEvents()
            names=set(api.server().service_names())
            if PROFILE.key=='work':
                assert runtime.learning is None and runtime.focus is None
                assert not names.intersection({'/LearningService','/FocusService'})
                assert {'/LinearService','/CodexService','/DailyService','/GitService','/EvaluationService'}<=names
                assert runtime.evaluation.snapshot()['config']['sharing'] is False
                assert window.focus_card.isHidden() and window.detail_focus.isHidden()
                import os
                if os.environ.get('ORBIT_EVALUATOR_BUILD')=='1':
                    from evaluation_ui import EvaluationDialog
                    evaluation_panel=EvaluationDialog(window)
                    from PyQt5.QtWidgets import QPushButton
                    assert any(button.text()=='应用更新' for button in evaluation_panel.findChildren(QPushButton))
                    assert [evaluation_panel.tabs.tabText(i) for i in range(evaluation_panel.tabs.count())]==['工作概览','日志与资料','人员与连接']
                    assert evaluation_panel.tabs.currentWidget() is evaluation_panel.overview_panel
                    evaluation_panel.open_progress_question()
                    assert evaluation_panel.question_window.scope()==('', '')
                    assert not evaluation_panel.question_window.ask_button.isEnabled()
                    from evaluation.mesh import ShareServer
                    import uuid
                    wire=ShareServer(Path(directory)/'wire-probe',str(uuid.uuid4()),'隔离自检',lambda:[])
                    wire._certificate()
                    assert not runtime.update_service.auto_tick
                    manager_checks=['manager-overview','manager-progress-questions','manager-update-entry']
            else:
                assert runtime.daily is None and runtime.station is None and runtime.codex is None
                assert not names.intersection({'/LinearService','/CodexService','/DailyService','/GitService','/EvaluationService'})
                from learning_content import BUILTIN_COURSE_ID
                from learning_ui import CourseReader
                runtime.learning.bind(task['id'],BUILTIN_COURSE_ID)
                reader=CourseReader(window,runtime.learning,task['id'],BUILTIN_COURSE_ID)
                assert len(reader.lesson_rows)==14
                reader.show_lesson(0)
                assert window.focus_card.isVisible()
                runtime.focus.start(task['id']); runtime.focus.pause()
            foreign=make_task('分类隔离检查','learn' if PROFILE.key=='work' else 'work')
            try: runtime.tasks.add(foreign)
            except ValueError: pass
            else: raise AssertionError('另一产品的任务不应被接受')
            try: runtime.tasks.update(task['id'],category=foreign['category'])
            except ValueError: pass
            else: raise AssertionError('分类变更不能绕过产品边界')
            assert runtime.tasks.get(task['id'])['category']==PROFILE.categories[0]
            runtime.tasks.delete(child['id'])
            from daily_summary import disabled_mcp_arguments
            assert disabled_mcp_arguments({'offline':{'command':'never-run'}})
            graph_checks=[]
            if runtime.graph:
                from urllib.request import urlopen
                before=runtime.graph.snapshot()
                for resource in ('/','/app.js','/app.css','/api/snapshot'):
                    with urlopen(runtime.graph.url+resource,timeout=3) as response: data=response.read()
                    assert data
                    if resource=='/api/snapshot':
                        observed=json.loads(data)
                        registered={row['name'] for row in observed['services'] if row['registered']}
                        assert registered==names
                        assert observed['edges']==before['edges']
                graph_checks=['graph-product-inventory','graph-http-assets','graph-query-does-not-pollute']
            print(json.dumps({'product':'evaluator' if EVALUATOR else PROFILE.key,'app_id':APP_ID,'app_version':APP_VERSION,'checks':['product-services','task-DAG','native-window','daily-mcp-config-override','utf8-state-reopen']+(['course-14-chapters'] if runtime.learning else [])+graph_checks+manager_checks,'network':False,'model_called':False}))
            return 0
        finally:
            if evaluation_panel:evaluation_panel.close();evaluation_panel.deleteLater()
            if reader: reader.close()
            if window:
                window.exiting=True; window.close(); window.drain_ui_workers(); window.deleteLater()
            runtime.close(apply_update=False)
