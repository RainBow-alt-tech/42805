import os
import re
import secrets
from datetime import datetime, timedelta
from functools import wraps
from urllib.parse import urlparse, urljoin

from flask import Flask, render_template, redirect, url_for, flash, request, session, abort, make_response
from flask_login import LoginManager, login_user, logout_user, login_required, current_user
from flask_wtf import FlaskForm
from flask_wtf.csrf import CSRFProtect
from wtforms import StringField, PasswordField, DecimalField, IntegerField, TextAreaField, SelectField, BooleanField, HiddenField
from wtforms.validators import DataRequired, Length, NumberRange, EqualTo, Regexp, Optional
from werkzeug.security import generate_password_hash, check_password_hash

from models import db, User, Dish, Order, OrderItem
import pandas as pd
from io import BytesIO

app = Flask(__name__)

app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY') or secrets.token_hex(32)
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///food_order.db'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['SESSION_COOKIE_SECURE'] = False
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(hours=24)
app.config['WTF_CSRF_ENABLED'] = True
app.config['WTF_CSRF_TIME_LIMIT'] = 3600

MAX_USERNAME_LENGTH = 20
MIN_PASSWORD_LENGTH = 6
MAX_PASSWORD_LENGTH = 128
MAX_DISH_NAME_LENGTH = 100
MAX_DESCRIPTION_LENGTH = 500
MAX_ADDRESS_LENGTH = 200
MAX_PHONE_LENGTH = 20
MIN_PRICE = 0.01
MAX_PRICE = 99999.99
MIN_QUANTITY = 1
MAX_QUANTITY = 99

db.init_app(app)
csrf = CSRFProtect(app)
login_manager = LoginManager(app)
login_manager.login_view = 'login'
login_manager.login_message_category = 'warning'
login_manager.session_protection = 'strong'

LOGIN_ATTEMPTS = {}
MAX_LOGIN_ATTEMPTS = 5
LOCKOUT_TIME = 300

@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))

def is_safe_url(target):
    from urllib.parse import urlparse
    ref_url = urlparse(request.host_url)
    test_url = urlparse(urljoin(request.host_url, target))
    return test_url.scheme in ('http', 'https') and ref_url.netloc == test_url.netloc

def check_login_attempts(username):
    now = datetime.now()
    if username in LOGIN_ATTEMPTS:
        attempts, lock_time = LOGIN_ATTEMPTS[username]
        if attempts >= MAX_LOGIN_ATTEMPTS:
            if now - lock_time < timedelta(seconds=LOCKOUT_TIME):
                remaining = int((timedelta(seconds=LOCKOUT_TIME) - (now - lock_time)).total_seconds())
                return False, f'账户已被锁定，请在 {remaining} 秒后重试'
            else:
                del LOGIN_ATTEMPTS[username]
    return True, None

def record_login_attempt(username, success):
    now = datetime.now()
    if success:
        if username in LOGIN_ATTEMPTS:
            del LOGIN_ATTEMPTS[username]
    else:
        if username in LOGIN_ATTEMPTS:
            attempts, _ = LOGIN_ATTEMPTS[username]
            LOGIN_ATTEMPTS[username] = (attempts + 1, now)
        else:
            LOGIN_ATTEMPTS[username] = (1, now)

def role_required(*roles):
    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            if not current_user.is_authenticated:
                return redirect(url_for('login'))
            if current_user.role not in roles:
                flash('权限不足', 'danger')
                return redirect(url_for('index'))
            return f(*args, **kwargs)
        return decorated_function
    return decorator

def sanitize_input(text):
    if text is None:
        return None
    text = str(text).strip()
    text = re.sub(r'<script.*?>.*?</script>', '', text, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r'javascript:', '', text, flags=re.IGNORECASE)
    text = re.sub(r'on\w+=', '', text, flags=re.IGNORECASE)
    return text

def validate_phone(phone):
    if not phone:
        return False
    phone = phone.strip()
    pattern = r'^1[3-9]\d{9}$|^0\d{2,3}-?\d{7,8}$'
    return bool(re.match(pattern, phone))

def generate_order_number():
    timestamp = datetime.now().strftime('%Y%m%d%H%M%S')
    random_suffix = ''.join(secrets.choice('0123456789') for _ in range(4))
    return f'FO{timestamp}{random_suffix}'

class RegistrationForm(FlaskForm):
    username = StringField('用户名', validators=[
        DataRequired(message='用户名不能为空'),
        Length(min=2, max=MAX_USERNAME_LENGTH, 
               message=f'用户名长度必须在 2-{MAX_USERNAME_LENGTH} 个字符之间'),
        Regexp(r'^[a-zA-Z0-9_\u4e00-\u9fa5]+$', 
               message='用户名只能包含字母、数字、下划线和中文')
    ])
    password = PasswordField('密码', validators=[
        DataRequired(message='密码不能为空'),
        Length(min=MIN_PASSWORD_LENGTH, max=MAX_PASSWORD_LENGTH,
               message=f'密码长度必须在 {MIN_PASSWORD_LENGTH}-{MAX_PASSWORD_LENGTH} 个字符之间')
    ])
    confirm_password = PasswordField('确认密码', validators=[
        DataRequired(message='请确认密码'),
        EqualTo('password', message='两次输入的密码不一致')
    ])
    role = SelectField('角色类型', choices=[
        ('user', '普通用户'),
        ('merchant', '商家')
    ], default='user')

class LoginForm(FlaskForm):
    username = StringField('用户名', validators=[
        DataRequired(message='用户名不能为空'),
        Length(max=MAX_USERNAME_LENGTH)
    ])
    password = PasswordField('密码', validators=[
        DataRequired(message='密码不能为空'),
        Length(max=MAX_PASSWORD_LENGTH)
    ])
    next = HiddenField()

class ChangePasswordForm(FlaskForm):
    old_password = PasswordField('原密码', validators=[
        DataRequired(message='请输入原密码')
    ])
    new_password = PasswordField('新密码', validators=[
        DataRequired(message='请输入新密码'),
        Length(min=MIN_PASSWORD_LENGTH, max=MAX_PASSWORD_LENGTH,
               message=f'密码长度必须在 {MIN_PASSWORD_LENGTH}-{MAX_PASSWORD_LENGTH} 个字符之间')
    ])
    confirm_password = PasswordField('确认新密码', validators=[
        DataRequired(message='请确认新密码'),
        EqualTo('new_password', message='两次输入的密码不一致')
    ])

class DishForm(FlaskForm):
    name = StringField('菜品名称', validators=[
        DataRequired(message='菜品名称不能为空'),
        Length(min=1, max=MAX_DISH_NAME_LENGTH,
               message=f'菜品名称长度不能超过 {MAX_DISH_NAME_LENGTH} 个字符')
    ])
    price = DecimalField('价格 (元)', validators=[
        DataRequired(message='价格不能为空'),
        NumberRange(min=MIN_PRICE, max=MAX_PRICE,
                    message=f'价格必须在 {MIN_PRICE}-{MAX_PRICE} 元之间')
    ], places=2)
    description = TextAreaField('菜品描述', validators=[
        Optional(),
        Length(max=MAX_DESCRIPTION_LENGTH,
               message=f'描述长度不能超过 {MAX_DESCRIPTION_LENGTH} 个字符')
    ])
    is_available = BooleanField('上架中', default=True)

class AddToCartForm(FlaskForm):
    quantity = IntegerField('数量', validators=[
        DataRequired(message='数量不能为空'),
        NumberRange(min=MIN_QUANTITY, max=MAX_QUANTITY,
                    message=f'数量必须在 {MIN_QUANTITY}-{MAX_QUANTITY} 之间')
    ], default=1)

class CheckoutForm(FlaskForm):
    delivery_address = TextAreaField('收货地址', validators=[
        DataRequired(message='收货地址不能为空'),
        Length(min=5, max=MAX_ADDRESS_LENGTH,
               message=f'收货地址长度必须在 5-{MAX_ADDRESS_LENGTH} 个字符之间')
    ])
    contact_phone = StringField('联系电话', validators=[
        DataRequired(message='联系电话不能为空'),
        Length(max=MAX_PHONE_LENGTH)
    ])
    
    def validate_contact_phone(self, field):
        if not validate_phone(field.data):
            raise ValueError('请输入有效的电话号码')

class OrderActionForm(FlaskForm):
    pass

@app.errorhandler(400)
def bad_request(error):
    flash('请求参数无效', 'danger')
    return redirect(url_for('index')), 400

@app.errorhandler(403)
def forbidden(error):
    flash('权限不足', 'danger')
    return redirect(url_for('index')), 403

@app.errorhandler(404)
def page_not_found(error):
    flash('页面不存在', 'danger')
    return redirect(url_for('index')), 404

@app.errorhandler(500)
def internal_error(error):
    db.session.rollback()
    flash('服务器内部错误，请稍后重试', 'danger')
    return redirect(url_for('index')), 500

@app.route('/')
def index():
    if current_user.is_authenticated:
        if current_user.role == 'admin':
            return redirect(url_for('admin_dashboard'))
        elif current_user.role == 'merchant':
            return redirect(url_for('merchant_dashboard'))
        else:
            return redirect(url_for('user_dashboard'))
    return render_template('index.html')

@app.route('/register', methods=['GET', 'POST'])
def register():
    if current_user.is_authenticated:
        return redirect(url_for('index'))
    
    form = RegistrationForm()
    
    if form.validate_on_submit():
        username = sanitize_input(form.username.data)
        
        if User.query.filter_by(username=username).first():
            flash('用户名已存在，请选择其他用户名', 'danger')
            return render_template('register.html', form=form)
        
        user = User(
            username=username,
            password=generate_password_hash(
                form.password.data,
                method='pbkdf2:sha256',
                salt_length=16
            ),
            role=form.role.data
        )
        
        try:
            db.session.add(user)
            db.session.commit()
            flash('注册成功！请使用新账号登录', 'success')
            return redirect(url_for('login'))
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'Registration error: {str(e)}')
            flash('注册失败，请稍后重试', 'danger')
    
    return render_template('register.html', form=form)

@app.route('/login', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated:
        return redirect(url_for('index'))
    
    form = LoginForm()
    
    if not form.next.data:
        next_page = request.args.get('next')
        if next_page and is_safe_url(next_page):
            form.next.data = next_page
    
    if form.validate_on_submit():
        username = sanitize_input(form.username.data)
        
        allowed, message = check_login_attempts(username)
        if not allowed:
            flash(message, 'danger')
            return render_template('login.html', form=form)
        
        user = User.query.filter_by(username=username).first()
        
        if user and check_password_hash(user.password, form.password.data):
            record_login_attempt(username, True)
            login_user(user, remember=False)
            flash('登录成功', 'success')
            
            next_page = form.next.data
            if next_page and is_safe_url(next_page):
                return redirect(next_page)
            
            return redirect(url_for('index'))
        else:
            record_login_attempt(username, False)
            flash('用户名或密码错误', 'danger')
    
    return render_template('login.html', form=form)

@app.route('/logout')
@login_required
def logout():
    logout_user()
    session.clear()
    flash('已安全退出登录', 'info')
    return redirect(url_for('login'))

@app.route('/change-password', methods=['GET', 'POST'])
@login_required
def change_password():
    form = ChangePasswordForm()
    
    if form.validate_on_submit():
        if not check_password_hash(current_user.password, form.old_password.data):
            flash('原密码错误', 'danger')
            return render_template('change_password.html', form=form)
        
        current_user.password = generate_password_hash(
            form.new_password.data,
            method='pbkdf2:sha256',
            salt_length=16
        )
        
        try:
            db.session.commit()
            flash('密码修改成功，请重新登录', 'success')
            logout_user()
            return redirect(url_for('login'))
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'Password change error: {str(e)}')
            flash('密码修改失败，请稍后重试', 'danger')
    
    return render_template('change_password.html', form=form)

@app.route('/user/dashboard')
@login_required
@role_required('user')
def user_dashboard():
    dishes = Dish.query.filter_by(is_available=True).all()
    form = AddToCartForm()
    return render_template('user/dashboard.html', dishes=dishes, form=form)

@app.route('/user/orders')
@login_required
@role_required('user')
def user_orders():
    orders = Order.query.filter_by(user_id=current_user.id).order_by(Order.created_at.desc()).all()
    return render_template('user/orders.html', orders=orders)

@app.route('/user/order/<int:order_id>')
@login_required
@role_required('user')
def user_order_detail(order_id):
    order = Order.query.get_or_404(order_id)
    if order.user_id != current_user.id:
        abort(403)
    
    cancel_form = OrderActionForm()
    return render_template('user/order_detail.html', order=order, cancel_form=cancel_form)

@app.route('/cart/add/<int:dish_id>', methods=['POST'])
@login_required
@role_required('user')
def add_to_cart(dish_id):
    dish = Dish.query.get_or_404(dish_id)
    
    if not dish.is_available:
        flash('该菜品已下架', 'danger')
        return redirect(url_for('user_dashboard'))
    
    form = AddToCartForm()
    
    if form.validate_on_submit():
        quantity = form.quantity.data
        
        if quantity > MAX_QUANTITY:
            flash(f'单次购买数量不能超过 {MAX_QUANTITY}', 'danger')
            return redirect(url_for('user_dashboard'))
        
        cart = session.get('cart', {})
        dish_id_str = str(dish_id)
        
        if dish_id_str in cart:
            new_quantity = cart[dish_id_str]['quantity'] + quantity
            if new_quantity > MAX_QUANTITY:
                flash(f'购物车中该菜品数量已达上限 {MAX_QUANTITY}', 'warning')
                new_quantity = MAX_QUANTITY
            cart[dish_id_str]['quantity'] = new_quantity
        else:
            cart[dish_id_str] = {
                'id': dish.id,
                'name': dish.name,
                'price': float(dish.price),
                'quantity': quantity,
                'merchant_id': dish.merchant_id
            }
        
        session['cart'] = cart
        session.modified = True
        flash(f'已添加 {quantity} 份 "{dish.name}" 到购物车', 'success')
    else:
        for field, errors in form.errors.items():
            for error in errors:
                flash(error, 'danger')
    
    return redirect(url_for('user_dashboard'))

@app.route('/cart')
@login_required
@role_required('user')
def view_cart():
    cart = session.get('cart', {})
    total = sum(item['price'] * item['quantity'] for item in cart.values())
    form = AddToCartForm()
    return render_template('user/cart.html', cart=cart, total=total, form=form)

@app.route('/cart/update/<int:dish_id>', methods=['POST'])
@login_required
@role_required('user')
def update_cart(dish_id):
    cart = session.get('cart', {})
    dish_id_str = str(dish_id)
    
    form = AddToCartForm()
    
    if form.validate_on_submit() and dish_id_str in cart:
        quantity = form.quantity.data
        
        if quantity <= 0:
            del cart[dish_id_str]
            flash('商品已从购物车移除', 'info')
        elif quantity > MAX_QUANTITY:
            flash(f'数量不能超过 {MAX_QUANTITY}', 'warning')
            cart[dish_id_str]['quantity'] = MAX_QUANTITY
        else:
            cart[dish_id_str]['quantity'] = quantity
        
        session['cart'] = cart
        session.modified = True
    
    return redirect(url_for('view_cart'))

@app.route('/cart/remove/<int:dish_id>', methods=['POST'])
@login_required
@role_required('user')
def remove_from_cart(dish_id):
    form = OrderActionForm()
    
    if form.validate_on_submit():
        cart = session.get('cart', {})
        dish_id_str = str(dish_id)
        
        if dish_id_str in cart:
            item_name = cart[dish_id_str]['name']
            del cart[dish_id_str]
            session['cart'] = cart
            session.modified = True
            flash(f'"{item_name}" 已从购物车移除', 'info')
    
    return redirect(url_for('view_cart'))

@app.route('/checkout', methods=['GET', 'POST'])
@login_required
@role_required('user')
def checkout():
    cart = session.get('cart', {})
    
    if not cart:
        flash('购物车为空，请先添加商品', 'warning')
        return redirect(url_for('view_cart'))
    
    merchant_ids = set(item['merchant_id'] for item in cart.values())
    if len(merchant_ids) > 1:
        flash('暂不支持同时购买不同商家的菜品，请分开结算', 'danger')
        return redirect(url_for('view_cart'))
    
    total = sum(item['price'] * item['quantity'] for item in cart.values())
    form = CheckoutForm()
    
    if form.validate_on_submit():
        delivery_address = sanitize_input(form.delivery_address.data)
        contact_phone = sanitize_input(form.contact_phone.data)
        
        merchant_id = list(merchant_ids)[0]
        
        try:
            order = Order(
                order_number=generate_order_number(),
                user_id=current_user.id,
                merchant_id=merchant_id,
                total_amount=total,
                delivery_address=delivery_address,
                contact_phone=contact_phone,
                status='pending'
            )
            db.session.add(order)
            db.session.flush()
            
            for dish_id_str, item in cart.items():
                order_item = OrderItem(
                    order_id=order.id,
                    dish_id=item['id'],
                    quantity=item['quantity'],
                    price=item['price']
                )
                db.session.add(order_item)
            
            db.session.commit()
            session.pop('cart', None)
            session.modified = True
            
            flash(f'订单 {order.order_number} 提交成功！等待商家接单', 'success')
            return redirect(url_for('user_order_detail', order_id=order.id))
            
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'Checkout error: {str(e)}')
            flash('订单提交失败，请稍后重试', 'danger')
    
    return render_template('user/checkout.html', cart=cart, total=total, form=form)

@app.route('/user/order/<int:order_id>/cancel', methods=['POST'])
@login_required
@role_required('user')
def cancel_order(order_id):
    order = Order.query.get_or_404(order_id)
    
    if order.user_id != current_user.id:
        abort(403)
    
    form = OrderActionForm()
    
    if form.validate_on_submit():
        if order.status not in ['pending']:
            flash('该订单状态不支持取消', 'danger')
            return redirect(url_for('user_order_detail', order_id=order.id))
        
        try:
            order.status = 'cancelled'
            db.session.commit()
            flash('订单已取消', 'info')
            return redirect(url_for('user_orders'))
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'Cancel order error: {str(e)}')
            flash('订单取消失败，请稍后重试', 'danger')
    
    return redirect(url_for('user_order_detail', order_id=order.id))

@app.route('/merchant/dashboard')
@login_required
@role_required('merchant')
def merchant_dashboard():
    dishes = Dish.query.filter_by(merchant_id=current_user.id).all()
    return render_template('merchant/dashboard.html', dishes=dishes)

@app.route('/merchant/dish/add', methods=['GET', 'POST'])
@login_required
@role_required('merchant')
def add_dish():
    form = DishForm()
    
    if form.validate_on_submit():
        name = sanitize_input(form.name.data)
        description = sanitize_input(form.description.data)
        
        dish = Dish(
            name=name,
            price=float(form.price.data),
            description=description,
            merchant_id=current_user.id,
            is_available=form.is_available.data
        )
        
        try:
            db.session.add(dish)
            db.session.commit()
            flash(f'菜品 "{name}" 添加成功', 'success')
            return redirect(url_for('merchant_dashboard'))
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'Add dish error: {str(e)}')
            flash('菜品添加失败，请稍后重试', 'danger')
    
    return render_template('merchant/dish_form.html', title='添加菜品', form=form)

@app.route('/merchant/dish/edit/<int:dish_id>', methods=['GET', 'POST'])
@login_required
@role_required('merchant')
def edit_dish(dish_id):
    dish = Dish.query.get_or_404(dish_id)
    
    if dish.merchant_id != current_user.id:
        abort(403)
    
    form = DishForm(obj=dish)
    
    if form.validate_on_submit():
        name = sanitize_input(form.name.data)
        description = sanitize_input(form.description.data)
        
        dish.name = name
        dish.price = float(form.price.data)
        dish.description = description
        dish.is_available = form.is_available.data
        
        try:
            db.session.commit()
            flash(f'菜品 "{name}" 更新成功', 'success')
            return redirect(url_for('merchant_dashboard'))
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'Edit dish error: {str(e)}')
            flash('菜品更新失败，请稍后重试', 'danger')
    
    return render_template('merchant/dish_form.html', title='编辑菜品', form=form, dish=dish)

@app.route('/merchant/dish/toggle/<int:dish_id>', methods=['POST'])
@login_required
@role_required('merchant')
def toggle_dish(dish_id):
    dish = Dish.query.get_or_404(dish_id)
    
    if dish.merchant_id != current_user.id:
        abort(403)
    
    form = OrderActionForm()
    
    if form.validate_on_submit():
        try:
            dish.is_available = not dish.is_available
            db.session.commit()
            status = '上架' if dish.is_available else '下架'
            flash(f'菜品 "{dish.name}" 已{status}', 'success')
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'Toggle dish error: {str(e)}')
            flash('操作失败，请稍后重试', 'danger')
    
    return redirect(url_for('merchant_dashboard'))

@app.route('/merchant/orders')
@login_required
@role_required('merchant')
def merchant_orders():
    status = request.args.get('status')
    if status:
        orders = Order.query.filter_by(
            merchant_id=current_user.id, 
            status=status
        ).order_by(Order.created_at.desc()).all()
    else:
        orders = Order.query.filter_by(
            merchant_id=current_user.id
        ).order_by(Order.created_at.desc()).all()
    
    return render_template('merchant/orders.html', orders=orders, current_status=status)

@app.route('/merchant/order/<int:order_id>')
@login_required
@role_required('merchant')
def merchant_order_detail(order_id):
    order = Order.query.get_or_404(order_id)
    
    if order.merchant_id != current_user.id:
        abort(403)
    
    action_form = OrderActionForm()
    return render_template('merchant/order_detail.html', order=order, action_form=action_form)

@app.route('/merchant/order/<int:order_id>/accept', methods=['POST'])
@login_required
@role_required('merchant')
def accept_order(order_id):
    order = Order.query.get_or_404(order_id)
    
    if order.merchant_id != current_user.id:
        abort(403)
    
    form = OrderActionForm()
    
    if form.validate_on_submit():
        if order.status != 'pending':
            flash('该订单已被处理', 'danger')
            return redirect(url_for('merchant_order_detail', order_id=order.id))
        
        try:
            order.status = 'accepted'
            db.session.commit()
            flash('订单已接单', 'success')
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'Accept order error: {str(e)}')
            flash('操作失败，请稍后重试', 'danger')
    
    return redirect(url_for('merchant_order_detail', order_id=order.id))

@app.route('/merchant/order/<int:order_id>/deliver', methods=['POST'])
@login_required
@role_required('merchant')
def deliver_order(order_id):
    order = Order.query.get_or_404(order_id)
    
    if order.merchant_id != current_user.id:
        abort(403)
    
    form = OrderActionForm()
    
    if form.validate_on_submit():
        if order.status != 'accepted':
            flash('该订单状态不正确，请先接单', 'danger')
            return redirect(url_for('merchant_order_detail', order_id=order.id))
        
        try:
            order.status = 'delivering'
            db.session.commit()
            flash('订单已开始配送', 'success')
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'Deliver order error: {str(e)}')
            flash('操作失败，请稍后重试', 'danger')
    
    return redirect(url_for('merchant_order_detail', order_id=order.id))

@app.route('/merchant/order/<int:order_id>/complete', methods=['POST'])
@login_required
@role_required('merchant')
def complete_order(order_id):
    order = Order.query.get_or_404(order_id)
    
    if order.merchant_id != current_user.id:
        abort(403)
    
    form = OrderActionForm()
    
    if form.validate_on_submit():
        if order.status != 'delivering':
            flash('该订单状态不正确，请先开始配送', 'danger')
            return redirect(url_for('merchant_order_detail', order_id=order.id))
        
        try:
            order.status = 'completed'
            db.session.commit()
            flash('订单已完成', 'success')
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'Complete order error: {str(e)}')
            flash('操作失败，请稍后重试', 'danger')
    
    return redirect(url_for('merchant_order_detail', order_id=order.id))

@app.route('/admin/dashboard')
@login_required
@role_required('admin')
def admin_dashboard():
    total_users = User.query.filter_by(role='user').count()
    total_merchants = User.query.filter_by(role='merchant').count()
    total_orders = Order.query.count()
    total_revenue = db.session.query(db.func.sum(Order.total_amount)).scalar() or 0
    
    pending_orders = Order.query.filter_by(status='pending').count()
    delivering_orders = Order.query.filter_by(status='delivering').count()
    completed_orders = Order.query.filter_by(status='completed').count()
    cancelled_orders = Order.query.filter_by(status='cancelled').count()
    
    recent_orders = Order.query.order_by(Order.created_at.desc()).limit(10).all()
    
    return render_template('admin/dashboard.html', 
                         total_users=total_users,
                         total_merchants=total_merchants,
                         total_orders=total_orders,
                         total_revenue=total_revenue,
                         pending_orders=pending_orders,
                         delivering_orders=delivering_orders,
                         completed_orders=completed_orders,
                         cancelled_orders=cancelled_orders,
                         recent_orders=recent_orders)

@app.route('/admin/orders')
@login_required
@role_required('admin')
def admin_orders():
    status = request.args.get('status')
    if status:
        orders = Order.query.filter_by(status=status).order_by(Order.created_at.desc()).all()
    else:
        orders = Order.query.order_by(Order.created_at.desc()).all()
    return render_template('admin/orders.html', orders=orders, current_status=status)

@app.route('/admin/export')
@login_required
@role_required('admin')
def export_data():
    export_type = request.args.get('type', 'orders')
    
    try:
        if export_type == 'orders':
            orders = Order.query.all()
            data = []
            for order in orders:
                for item in order.items:
                    data.append({
                        '订单号': order.order_number,
                        '用户': order.customer.username,
                        '商家': order.merchant.username,
                        '菜品': item.dish.name,
                        '数量': item.quantity,
                        '单价': item.price,
                        '小计': item.price * item.quantity,
                        '订单总金额': order.total_amount,
                        '状态': get_status_text(order.status),
                        '收货地址': order.delivery_address,
                        '联系电话': order.contact_phone,
                        '下单时间': order.created_at.strftime('%Y-%m-%d %H:%M:%S')
                    })
            
            df = pd.DataFrame(data)
            output = BytesIO()
            df.to_excel(output, index=False, engine='openpyxl')
            output.seek(0)
            
            response = make_response(output.getvalue())
            response.headers['Content-Type'] = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
            response.headers['Content-Disposition'] = f'attachment; filename=orders_{datetime.now().strftime("%Y%m%d%H%M%S")}.xlsx'
            return response
        
        elif export_type == 'users':
            users = User.query.all()
            data = []
            for user in users:
                data.append({
                    '用户ID': user.id,
                    '用户名': user.username,
                    '角色': get_role_text(user.role),
                    '注册时间': user.created_at.strftime('%Y-%m-%d %H:%M:%S')
                })
            
            df = pd.DataFrame(data)
            output = BytesIO()
            df.to_excel(output, index=False, engine='openpyxl')
            output.seek(0)
            
            response = make_response(output.getvalue())
            response.headers['Content-Type'] = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
            response.headers['Content-Disposition'] = f'attachment; filename=users_{datetime.now().strftime("%Y%m%d%H%M%S")}.xlsx'
            return response
    
    except Exception as e:
        app.logger.error(f'Export error: {str(e)}')
        flash('数据导出失败，请稍后重试', 'danger')
        return redirect(url_for('admin_dashboard'))
    
    flash('导出类型无效', 'danger')
    return redirect(url_for('admin_dashboard'))

def get_status_text(status):
    status_map = {
        'pending': '待接单',
        'accepted': '已接单',
        'delivering': '配送中',
        'completed': '已完成',
        'cancelled': '已取消'
    }
    return status_map.get(status, status)

def get_role_text(role):
    role_map = {
        'user': '普通用户',
        'merchant': '商家',
        'admin': '管理员'
    }
    return role_map.get(role, role)

app.jinja_env.filters['status_text'] = get_status_text
app.jinja_env.filters['role_text'] = get_role_text

def init_db():
    with app.app_context():
        db.create_all()
        
        if not User.query.filter_by(username='admin').first():
            admin = User(
                username='admin',
                password=generate_password_hash(
                    'admin123',
                    method='pbkdf2:sha256',
                    salt_length=16
                ),
                role='admin'
            )
            db.session.add(admin)
        
        if not User.query.filter_by(username='merchant').first():
            merchant = User(
                username='merchant',
                password=generate_password_hash(
                    '123456',
                    method='pbkdf2:sha256',
                    salt_length=16
                ),
                role='merchant'
            )
            db.session.add(merchant)
            db.session.flush()
            
            sample_dishes = [
                {'name': '红烧牛肉面', 'price': 25.0, 'description': '经典红烧牛肉面，牛肉软烂入味'},
                {'name': '宫保鸡丁', 'price': 22.0, 'description': '经典川菜，鸡肉鲜嫩，花生酥脆'},
                {'name': '糖醋排骨', 'price': 28.0, 'description': '酸甜可口，外酥里嫩'},
                {'name': '麻婆豆腐', 'price': 18.0, 'description': '麻辣鲜香，豆腐嫩滑'},
                {'name': '鱼香肉丝', 'price': 20.0, 'description': '鱼香味型，肉丝嫩滑'},
            ]
            
            for dish_data in sample_dishes:
                dish = Dish(
                    name=dish_data['name'],
                    price=dish_data['price'],
                    description=dish_data['description'],
                    merchant_id=merchant.id,
                    is_available=True
                )
                db.session.add(dish)
        
        if not User.query.filter_by(username='user').first():
            user = User(
                username='user',
                password=generate_password_hash(
                    '123456',
                    method='pbkdf2:sha256',
                    salt_length=16
                ),
                role='user'
            )
            db.session.add(user)
        
        db.session.commit()
        print('数据库初始化完成！')
        print('默认账号：')
        print('  管理员: admin / admin123')
        print('  商家: merchant / 123456')
        print('  用户: user / 123456')

if __name__ == '__main__':
    init_db()
    print('\n启动服务器...')
    print('访问地址: http://localhost:5000')
    app.run(debug=False, host='0.0.0.0', port=5000)
