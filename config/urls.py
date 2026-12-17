from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import path

from leads import views

urlpatterns = [
    path('', views.home, name='home'),
    path('search/<int:pk>/', views.search_progress, name='search_progress'),
    path('search/<int:pk>/status/', views.search_status, name='search_status'),
    path('search/<int:pk>/results/', views.search_results, name='search_results'),
    path('search/<int:pk>/more/', views.get_more, name='get_more'),
    path('search/<int:pk>/export/', views.export_csv, name='export_csv'),
    path('lead/<int:pk>/status/', views.set_lead_status, name='set_lead_status'),
    path('login/', auth_views.LoginView.as_view(), name='login'),
    path('logout/', auth_views.LogoutView.as_view(), name='logout'),
    path('admin/', admin.site.urls),
]
