import os
import random
import string
from datetime import datetime
from functools import wraps
from flask import Flask, render_template, redirect, url_for, flash, request, session, jsonify
from flask_login import LoginManager, login_user, logout_user, login_required, current_user
from werkzeug.security import generate_password_hash, check_password_hash
from models import db, User, Dish, Order, OrderItem
import pandas as pd
from io import BytesIO
from flask import make_response

app = Flask(__name__)
app.config['SECRET_KEY'] = 'dev-key-12345'
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///food_order.db'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

db.init_app(app)
login_manager = LoginManager(app)
login_manager.login_view = 'login'

@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))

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

def generate_order_number():
    return 'FO' + datetime.now().strftime('%Y%m%d%H%M%S') + ''.join(random.choices(string.digits, k=4))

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
    
    if request.method == 'POST':
        username = request.form.get('username')
        password = request.form.get('password')
        confirm_password = request.form.get('confirm_password')
        role = request.form.get('role', 'user')
        
        if not username or not password:
            flash('用户名和密码不能为空', 'danger')
            return redirect(url_for('register'))
        
        if password != confirm_password:
            flash('两次密码输入不一致', 'danger')
            return redirect(url_for('register'))
        
        if User.query.filter_by(username=username).first():
            flash('用户名已存在', 'danger')
            return redirect(url_for('register'))
        
        user = User(
            username=username,
            password=generate_password_hash(password),
            role=role
        )
        db.session.add(user)
        db.session.commit()
        
        flash('注册成功，请登录', 'success')
        return redirect(url_for('login'))
    
    return render_template('register.html')

@app.route('/login', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated:
        return redirect(url_for('index'))
    
    if request.method == 'POST':
        username = request.form.get('username')
        password = request.form.get('password')
        
        user = User.query.filter_by(username=username).first()
        
        if not user or not check_password_hash(user.password, password):
            flash('用户名或密码错误', 'danger')
            return redirect(url_for('login'))
        
        login_user(user)
        flash('登录成功', 'success')
        
        next_page = request.args.get('next')
        if next_page:
            return redirect(next_page)
        
        return redirect(url_for('index'))
    
    return render_template('login.html')

@app.route('/logout')
@login_required
def logout():
    logout_user()
    flash('已退出登录', 'info')
    return redirect(url_for('login'))

@app.route('/user/dashboard')
@login_required
@role_required('user')
def user_dashboard():
    dishes = Dish.query.filter_by(is_available=True).all()
    return render_template('user/dashboard.html', dishes=dishes)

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
        flash('无权访问该订单', 'danger')
        return redirect(url_for('user_orders'))
    return render_template('user/order_detail.html', order=order)

@app.route('/cart/add/<int:dish_id>', methods=['POST'])
@login_required
@role_required('user')
def add_to_cart(dish_id):
    dish = Dish.query.get_or_404(dish_id)
    if not dish.is_available:
        flash('该菜品已下架', 'danger')
        return redirect(url_for('user_dashboard'))
    
    quantity = int(request.form.get('quantity', 1))
    
    cart = session.get('cart', {})
    if str(dish_id) in cart:
        cart[str(dish_id)]['quantity'] += quantity
    else:
        cart[str(dish_id)] = {
            'id': dish.id,
            'name': dish.name,
            'price': dish.price,
            'quantity': quantity,
            'merchant_id': dish.merchant_id
        }
    session['cart'] = cart
    flash('已添加到购物车', 'success')
    return redirect(url_for('user_dashboard'))

@app.route('/cart')
@login_required
@role_required('user')
def view_cart():
    cart = session.get('cart', {})
    total = sum(item['price'] * item['quantity'] for item in cart.values())
    return render_template('user/cart.html', cart=cart, total=total)

@app.route('/cart/update/<int:dish_id>', methods=['POST'])
@login_required
@role_required('user')
def update_cart(dish_id):
    cart = session.get('cart', {})
    quantity = int(request.form.get('quantity', 1))
    
    if str(dish_id) in cart:
        if quantity <= 0:
            del cart[str(dish_id)]
        else:
            cart[str(dish_id)]['quantity'] = quantity
        session['cart'] = cart
    
    return redirect(url_for('view_cart'))

@app.route('/cart/remove/<int:dish_id>')
@login_required
@role_required('user')
def remove_from_cart(dish_id):
    cart = session.get('cart', {})
    if str(dish_id) in cart:
        del cart[str(dish_id)]
        session['cart'] = cart
    return redirect(url_for('view_cart'))

@app.route('/checkout', methods=['GET', 'POST'])
@login_required
@role_required('user')
def checkout():
    cart = session.get('cart', {})
    if not cart:
        flash('购物车为空', 'danger')
        return redirect(url_for('view_cart'))
    
    merchant_ids = set(item['merchant_id'] for item in cart.values())
    if len(merchant_ids) > 1:
        flash('暂不支持同时购买不同商家的菜品', 'danger')
        return redirect(url_for('view_cart'))
    
    total = sum(item['price'] * item['quantity'] for item in cart.values())
    
    if request.method == 'POST':
        delivery_address = request.form.get('delivery_address')
        contact_phone = request.form.get('contact_phone')
        
        if not delivery_address or not contact_phone:
            flash('请填写收货地址和联系电话', 'danger')
            return redirect(url_for('checkout'))
        
        merchant_id = list(merchant_ids)[0]
        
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
        
        for dish_id, item in cart.items():
            order_item = OrderItem(
                order_id=order.id,
                dish_id=item['id'],
                quantity=item['quantity'],
                price=item['price']
            )
            db.session.add(order_item)
        
        db.session.commit()
        session.pop('cart', None)
        
        flash('订单提交成功！等待商家接单', 'success')
        return redirect(url_for('user_order_detail', order_id=order.id))
    
    return render_template('user/checkout.html', cart=cart, total=total)

@app.route('/user/pay/<int:order_id>', methods=['POST'])
@login_required
@role_required('user')
def pay_order(order_id):
    order = Order.query.get_or_404(order_id)
    if order.user_id != current_user.id:
        flash('无权操作该订单', 'danger')
        return redirect(url_for('user_orders'))
    
    if order.status != 'pending':
        flash('该订单已支付或已取消', 'danger')
        return redirect(url_for('user_order_detail', order_id=order.id))
    
    flash('支付成功！等待商家接单', 'success')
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
    if request.method == 'POST':
        name = request.form.get('name')
        price = request.form.get('price')
        description = request.form.get('description')
        
        if not name or not price:
            flash('菜品名称和价格不能为空', 'danger')
            return redirect(url_for('add_dish'))
        
        try:
            price = float(price)
            if price <= 0:
                raise ValueError
        except ValueError:
            flash('价格必须是有效的正数', 'danger')
            return redirect(url_for('add_dish'))
        
        dish = Dish(
            name=name,
            price=price,
            description=description,
            merchant_id=current_user.id,
            is_available=True
        )
        db.session.add(dish)
        db.session.commit()
        
        flash('菜品添加成功', 'success')
        return redirect(url_for('merchant_dashboard'))
    
    return render_template('merchant/dish_form.html', title='添加菜品')

@app.route('/merchant/dish/edit/<int:dish_id>', methods=['GET', 'POST'])
@login_required
@role_required('merchant')
def edit_dish(dish_id):
    dish = Dish.query.get_or_404(dish_id)
    if dish.merchant_id != current_user.id:
        flash('无权编辑该菜品', 'danger')
        return redirect(url_for('merchant_dashboard'))
    
    if request.method == 'POST':
        name = request.form.get('name')
        price = request.form.get('price')
        description = request.form.get('description')
        is_available = request.form.get('is_available') == 'on'
        
        if not name or not price:
            flash('菜品名称和价格不能为空', 'danger')
            return redirect(url_for('edit_dish', dish_id=dish_id))
        
        try:
            price = float(price)
            if price <= 0:
                raise ValueError
        except ValueError:
            flash('价格必须是有效的正数', 'danger')
            return redirect(url_for('edit_dish', dish_id=dish_id))
        
        dish.name = name
        dish.price = price
        dish.description = description
        dish.is_available = is_available
        
        db.session.commit()
        flash('菜品更新成功', 'success')
        return redirect(url_for('merchant_dashboard'))
    
    return render_template('merchant/dish_form.html', title='编辑菜品', dish=dish)

@app.route('/merchant/dish/toggle/<int:dish_id>')
@login_required
@role_required('merchant')
def toggle_dish(dish_id):
    dish = Dish.query.get_or_404(dish_id)
    if dish.merchant_id != current_user.id:
        flash('无权操作该菜品', 'danger')
        return redirect(url_for('merchant_dashboard'))
    
    dish.is_available = not dish.is_available
    db.session.commit()
    
    status = '上架' if dish.is_available else '下架'
    flash(f'菜品已{status}', 'success')
    return redirect(url_for('merchant_dashboard'))

@app.route('/merchant/orders')
@login_required
@role_required('merchant')
def merchant_orders():
    orders = Order.query.filter_by(merchant_id=current_user.id).order_by(Order.created_at.desc()).all()
    return render_template('merchant/orders.html', orders=orders)

@app.route('/merchant/order/<int:order_id>')
@login_required
@role_required('merchant')
def merchant_order_detail(order_id):
    order = Order.query.get_or_404(order_id)
    if order.merchant_id != current_user.id:
        flash('无权访问该订单', 'danger')
        return redirect(url_for('merchant_orders'))
    return render_template('merchant/order_detail.html', order=order)

@app.route('/merchant/order/<int:order_id>/accept')
@login_required
@role_required('merchant')
def accept_order(order_id):
    order = Order.query.get_or_404(order_id)
    if order.merchant_id != current_user.id:
        flash('无权操作该订单', 'danger')
        return redirect(url_for('merchant_orders'))
    
    if order.status != 'pending':
        flash('该订单已被处理', 'danger')
        return redirect(url_for('merchant_order_detail', order_id=order.id))
    
    order.status = 'accepted'
    db.session.commit()
    flash('订单已接单', 'success')
    return redirect(url_for('merchant_order_detail', order_id=order.id))

@app.route('/merchant/order/<int:order_id>/deliver')
@login_required
@role_required('merchant')
def deliver_order(order_id):
    order = Order.query.get_or_404(order_id)
    if order.merchant_id != current_user.id:
        flash('无权操作该订单', 'danger')
        return redirect(url_for('merchant_orders'))
    
    if order.status != 'accepted':
        flash('该订单状态不正确', 'danger')
        return redirect(url_for('merchant_order_detail', order_id=order.id))
    
    order.status = 'delivering'
    db.session.commit()
    flash('订单已开始配送', 'success')
    return redirect(url_for('merchant_order_detail', order_id=order.id))

@app.route('/merchant/order/<int:order_id>/complete')
@login_required
@role_required('merchant')
def complete_order(order_id):
    order = Order.query.get_or_404(order_id)
    if order.merchant_id != current_user.id:
        flash('无权操作该订单', 'danger')
        return redirect(url_for('merchant_orders'))
    
    if order.status != 'delivering':
        flash('该订单状态不正确', 'danger')
        return redirect(url_for('merchant_order_detail', order_id=order.id))
    
    order.status = 'completed'
    db.session.commit()
    flash('订单已完成', 'success')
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
    
    recent_orders = Order.query.order_by(Order.created_at.desc()).limit(10).all()
    
    return render_template('admin/dashboard.html', 
                         total_users=total_users,
                         total_merchants=total_merchants,
                         total_orders=total_orders,
                         total_revenue=total_revenue,
                         pending_orders=pending_orders,
                         delivering_orders=delivering_orders,
                         completed_orders=completed_orders,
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
    return render_template('admin/orders.html', orders=orders)

@app.route('/admin/export')
@login_required
@role_required('admin')
def export_data():
    export_type = request.args.get('type', 'orders')
    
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
    
    flash('导出类型无效', 'danger')
    return redirect(url_for('admin_dashboard'))

def get_status_text(status):
    status_map = {
        'pending': '待接单',
        'accepted': '已接单',
        'delivering': '配送中',
        'completed': '已完成'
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
                password=generate_password_hash('admin123'),
                role='admin'
            )
            db.session.add(admin)
        
        if not User.query.filter_by(username='merchant').first():
            merchant = User(
                username='merchant',
                password=generate_password_hash('123456'),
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
                password=generate_password_hash('123456'),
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
    app.run(debug=True, host='0.0.0.0', port=5000)
