from django.urls import path

from . import views

app_name = "studies"

urlpatterns = [
    path("studies/new/", views.home, name="home"),
    path("studies/", views.project_list, name="list"),
    path("studies/upload/", views.upload, name="upload"),
    path("studies/demo/", views.demo, name="demo"),
    path("studies/<int:pk>/name/", views.name_step, name="name"),
    path("studies/<int:pk>/greenhouse/", views.greenhouse_step, name="greenhouse"),
    path("studies/<int:pk>/sensors/", views.sensors_step, name="sensors"),
    path("studies/<int:pk>/analysis/", views.analysis_step, name="analysis"),
    path("studies/<int:pk>/export/<str:kind>.csv", views.export, name="export"),
]
