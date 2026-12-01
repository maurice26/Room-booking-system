from django.contrib.auth import views as auth_views
from django.urls import path

from . import views

urlpatterns = [
    path('staff/login/', auth_views.LoginView.as_view(
        template_name='rooms/login.html',
        redirect_authenticated_user=True,
    ), name='login'),
    path('', views.public_home, name='home'),
    path('logout/', auth_views.LogoutView.as_view(), name='logout'),
    path('rooms/', views.public_room_list, name='public_room_list'),
    path('dashboard/', views.room_list, name='room_list'),
    path('approvals/', views.booking_approvals, name='booking_approvals'),
    path('approvals/<int:pk>/<str:decision>/confirm/', views.review_booking_action, name='review_booking_action'),
    path('approvals/<int:pk>/<str:decision>/', views.decide_booking, name='decide_booking'),
    path('manage/', views.management_home, name='management_home'),
    path('manage/<str:resource>/', views.manage_resource, name='manage_resource'),
    path('r/<uuid:pk>/', views.room_scan, name='room_scan'),
    path('r/<uuid:pk>/book/', views.book_room, name='book_room'),
    path('r/<uuid:pk>/attendance/', views.mark_attendance, name='mark_attendance'),
    path('booking/<uuid:token>/', views.booking_confirmation, name='booking_confirmation'),
    path('r/<uuid:pk>/qr/', views.room_qr_print, name='room_qr_print'),
    path('r/<uuid:pk>/qr.png', views.room_qr_image, name='room_qr_image'),
]
