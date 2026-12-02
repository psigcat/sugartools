from __future__ import annotations

from typing import Any, Callable

from qgis.core import (
    Qgis,
    QgsApplication,
    QgsMapLayer,
    QgsProcessingContext,
    QgsProcessingFeedback,
    QgsProject,
    QgsTask,
)


class BackgroundRunner:
    """
    Runs heavy Processing or database functions off the main UI thread
    while keeping a WaitingSpinner animating smoothly.
    """

    def __init__(self, spinner=None, iface=None) -> None:
        self.spinner = spinner
        self.iface = iface
        self._active_tasks: set[QgsTask] = set()

    def run(
        self,
        fn: Callable[..., Any],
        *args: Any,
        description: str = "Running plugin task...",
        on_success: Callable[[Any], None] | None = None,
        on_error: Callable[[Exception], None] | None = None,
        inject_processing: bool = False,
        **kwargs: Any,
    ) -> QgsTask:
        """
        Executes `fn(*args, **kwargs)` in a background thread.

        :param inject_processing: If True, creates thread-safe `context` and `feedback`
                                  objects and passes them as keyword arguments to `fn`.
        """

        def _worker(task: QgsTask) -> Any:
            call_kwargs = dict(kwargs)

            if inject_processing:
                context = QgsProcessingContext()
                context.setProject(QgsProject.instance())
                feedback = QgsProcessingFeedback()
                feedback.progressChanged.connect(task.setProgress)
                call_kwargs["context"] = context
                call_kwargs["feedback"] = feedback

            result = fn(*args, **call_kwargs)

            # CRITICAL: Any QObject/QgsMapLayer created in a worker thread must be
            # moved to the main Qt thread before the worker thread exits!
            main_thread = QgsApplication.instance().thread()
            if isinstance(result, QgsMapLayer):
                result.moveToThread(main_thread)
            elif isinstance(result, (list, tuple)):
                for item in result:
                    if isinstance(item, QgsMapLayer):
                        item.moveToThread(main_thread)

            return result

        def _finished(exception: Exception | None, result: Any = None) -> None:
            self._active_tasks.discard(task)
            if self.spinner is not None:
                self.spinner.stop()

            if exception is not None:
                if on_error is not None:
                    on_error(exception)
                elif self.iface is not None:
                    self.iface.messageBar().pushMessage(
                        "Plugin Error", str(exception), level=Qgis.MessageLevel.Critical
                    )
                return

            if on_success is not None:
                on_success(result)

        task = QgsTask.fromFunction(description, _worker, on_finished=_finished)
        self._active_tasks.add(task)

        if self.spinner is not None:
            self.spinner.start()

        QgsApplication.taskManager().addTask(task)
        return task