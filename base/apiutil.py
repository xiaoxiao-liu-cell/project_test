import json
import re
from json.decoder import JSONDecodeError

import allure
import jsonpath

from common.assertions import Assertions
from common.debugtalk import DebugTalk
from common.readyaml import get_testcase_yaml, ReadYamlData
from common.recordlog import logs
from common.sendrequest import SendRequest
from conf.operationConfig import OperationConfig
from conf.setting import FILE_PATH


'''
文件功能：把复杂的请求逻辑（加密、变量替换、关联提取）全部黑盒化，编写测试用例只需要写简单的yaml文件
这个框架会自动读YAML，自动识别${},自动调用replace_load替换成真实值，自动发请求，自动断言
'''
class RequestBase:

    def __init__(self):
        self.run = SendRequest()#实例化发送请求的对象
        self.conf = OperationConfig()#封装读取*.ini配置文件
        self.read = ReadYamlData()
        self.asserts = Assertions()

    def replace_load(self, data):
        """
        yaml数据替换解析
        data:从yaml文件中读出来的原始数据（请求头、请求体、断言规则等）
        就是将时间戳、真实的token、sign等数据传递给在yaml中占位的符号
        类似于Jmeter中的全局变量的，token是登录接口返回的数据，传递给用户管理接口
        """
        str_data = data
        if not isinstance(data, str):
            '''
            将ymal文中的内容转为JSON格式的字符串
            yaml读出来的data通常是字典格式 {"password":"${md5(123)}"} ,将其转化为字符串格式，'{"password":"${md5(123)}"}',方便查找${},方便替换，而字典数据一层一层嵌套，需要大量遍历操作
            
            涉及到python中字符串的语法：
            字符串.count('子字符串')：返回子字符串在字符串中出现的全部次数
            字符串.index('子字符串'):返回子字符串在字符串第一次出现的索引值
            字符串[start,end]:返回字符串中start索引至end索引之间的子字符串内容
            字符串.replace('子字符串1','子字符串2') :将字符串中的子字符串2替换成子字符串1 ,返回替换后的结果
            索引值从0开始         
            '''
            str_data = json.dumps(data, ensure_ascii=False)#现在的str_data就是字符串格式
            # print('从yaml文件获取的原始数据：', str_data)
        for i in range(str_data.count('${')): #count('${') 返回字符串中出现${字符串的全部次数
            if '${' in str_data and '}' in str_data:
                start_index = str_data.index('$') #index('$') 返回查找的字符串$第一次出现的索引
                end_index = str_data.index('}', start_index) #start_index这个位置开始，返回查找的字符串}第一次出现的索引
                ref_all_params = str_data[start_index:end_index + 1] #提取完整的占位符字符串（如 ref_all_params = ${func_name(param)}）
                # 取出yaml文件的函数名
                func_name = ref_all_params[2:ref_all_params.index("(")]
                # 取出函数里面的参数
                func_params = ref_all_params[ref_all_params.index("(") + 1:ref_all_params.index(")")]
                # 传入替换的参数获取对应的值,类的反射----getattr,setattr,del....
                extract_data = getattr(DebugTalk(), func_name)(*func_params.split(',') if func_params else "")
                '''
                DebugTalk类实例化一个DebugTalk对象
                getattr()函数是python内置的通过字符串名称获取对象的属性/方法
                这里就可以理解为调用DebugTalk类中的名字为func_name的方法
                (*func_params.split(',') if func_params else "") 可以分解为：
                if func_params:  # 如果有参数
                     args = func_params.split(',')  # 按逗号分割成列表  然后使用 * 解包
                else:  # 如果没有参数
                     args = ""  # 空字符串
                     
                extract_data = DebugTalk().func_name("func_params1", "func_params2")
                extract_data用于接收func_name()的执行结果
                '''

                if extract_data and isinstance(extract_data, list):#如果执行结果不为空，且为列表形式
                    extract_data = ','.join(e for e in extract_data)#将列表转化为逗号分隔的字符串
                str_data = str_data.replace(ref_all_params, str(extract_data))#将处理后的结果extract_data替换原始的占位字符串ref_all_params
                # print('通过解析后替换的数据：', str_data)

        # 还原数据
        if data and isinstance(data, dict):#检查data是否为空且是否是字典类型
            data = json.loads(str_data)
        else:
            data = str_data
        return data

    def specification_yaml(self, base_info, test_case):
        """
        牛逼！！！！
        这个函数完成了整个接口测试流程：将传入的的测试用例转换为实际的 HTTP 请求，并处理断言、参数提取等操作

        [baseInfo:
        {
          api_name: 新增用户
          url: /dar/user/addUser
          method: POST
          header:Content-Type: application/x-www-form-urlencoded;charset=UTF-8
          },
         testCase:
         {
             case_name: 正常新增用户  ---这是元数据，用例描述
             data: ---这是请求参数
             {
              username: testadduser
              password: tset6789890
              role_id: 123456789
              dates: '2023-12-31'
              phone: 13800000000
              token: ${get_extract_data(token)}
              }
            validation:             ---这是断言规则
            {
               contains: { 'status_code': 200 }
               contains: { 'msg': '新增成功' }
               }
         }
        ]

        :param base_info: yaml文件里面的baseInfo
        :param test_case: yaml文件里面的testCase
        :return:

        extract 就是从响应中抓取数据并保存下来，给后面的用例用的工具
        """
        try:
            #获取配置 替换变量
            params_type = ['data', 'json', 'params']
            url_host = self.conf.get_section_for_data('api_envi', 'host') #读取config.ini文件中api_envi配置的host选项值
            api_name = base_info['api_name']
            allure.attach(api_name, f'接口名称：{api_name}', allure.attachment_type.TEXT) #添加附件到allure测试报告框架中 api_name:附件的内容 f'接口名称：{api_name}'：附件标题 allure.attachment_type.TEXT：附件类型
            url = url_host + base_info['url']
            allure.attach(api_name, f'接口地址：{url}', allure.attachment_type.TEXT)
            method = base_info['method']
            allure.attach(api_name, f'请求方法：{method}', allure.attachment_type.TEXT)
            header = self.replace_load(base_info['header'])
            allure.attach(api_name, f'请求头：{header}', allure.attachment_type.TEXT)
            # 处理cookie
            cookie = None
            if base_info.get('cookies') is not None:
                cookie = eval(self.replace_load(base_info['cookies']))#eval()将数据变成真正的字典
            case_name = test_case.pop('case_name') #删除元数据
            allure.attach(api_name, f'测试用例名称：{case_name}', allure.attachment_type.TEXT)
            # 预处理断言数据
            val = self.replace_load(test_case.get('validation'))
            test_case['validation'] = val
            validation = eval(test_case.pop('validation'))
            # 处理参数提取
            extract = test_case.pop('extract', None)
            extract_list = test_case.pop('extract_list', None)
            # 处理接口的请求参数
            for key, value in test_case.items():
                if key in params_type:
                    test_case[key] = self.replace_load(value)

            # 处理文件上传接口
            file, files = test_case.pop('files', None), None
            if file is not None:
                for fk, fv in file.items():
                    allure.attach(json.dumps(file), '导入文件')
                    files = {fk: open(fv, mode='rb')}
            # 发送请求

            res = self.run.run_main(name=api_name, url=url, case_name=case_name, header=header, method=method,
                                    file=files, cookies=cookie, **test_case)
            status_code = res.status_code
            allure.attach(self.allure_attach_response(res.json()), '接口响应信息', allure.attachment_type.TEXT)

            try:
                res_json = json.loads(res.text)  # 把json格式转换成字典
                if extract is not None:
                    self.extract_data(extract, res.text)
                if extract_list is not None:
                    self.extract_data_list(extract_list, res.text)
                # 处理断言
                self.asserts.assert_result(validation, res_json, status_code)
            except JSONDecodeError as js:
                logs.error('系统异常或接口未请求！')
                raise js
            except Exception as e:
                logs.error(e)
                raise e

        except Exception as e:
            raise e

    @classmethod
    def allure_attach_response(cls, response):
        if isinstance(response, dict):
            allure_response = json.dumps(response, ensure_ascii=False, indent=4)
        else:
            allure_response = response
        return allure_response

    def extract_data(self, testcase_extarct, response):
        """
        提取接口的返回值，支持正则表达式和json提取器
        :param testcase_extarct: testcase文件yaml中的extract值
        :param response: 接口的实际返回值
        :return:
        """
        try:
            pattern_lst = ['(.*?)', '(.+?)', r'(\d)', r'(\d*)']
            for key, value in testcase_extarct.items():

                # 处理正则表达式提取
                for pat in pattern_lst:
                    if pat in value:
                        ext_lst = re.search(value, response)
                        if pat in [r'(\d+)', r'(\d*)']:
                            extract_data = {key: int(ext_lst.group(1))}
                        else:
                            extract_data = {key: ext_lst.group(1)}
                        self.read.write_yaml_data(extract_data)
                # 处理json提取参数
                if '$' in value:
                    ext_json = jsonpath.jsonpath(json.loads(response), value)[0]
                    if ext_json:
                        extarct_data = {key: ext_json}
                        logs.info('提取接口的返回值：', extarct_data)
                    else:
                        extarct_data = {key: '未提取到数据，请检查接口返回值是否为空！'}
                    self.read.write_yaml_data(extarct_data)#将响应后的数据（如token等）提取出来，存入extract.yaml文件
        except Exception as e:
            logs.error(e)

    def extract_data_list(self, testcase_extract_list, response):
        """
        提取多个参数，支持正则表达式和json提取，提取结果以列表形式返回
        :param testcase_extract_list: yaml文件中的extract_list信息
        :param response: 接口的实际返回值,str类型
        :return:
        """
        try:
            for key, value in testcase_extract_list.items():
                if "(.+?)" in value or "(.*?)" in value:
                    ext_list = re.findall(value, response, re.S)
                    if ext_list:
                        extract_date = {key: ext_list}
                        logs.info('正则提取到的参数：%s' % extract_date)
                        self.read.write_yaml_data(extract_date)
                if "$" in value:
                    # 增加提取判断，有些返回结果为空提取不到，给一个默认值
                    ext_json = jsonpath.jsonpath(json.loads(response), value)
                    if ext_json:
                        extract_date = {key: ext_json}
                    else:
                        extract_date = {key: "未提取到数据，该接口返回结果可能为空"}
                    logs.info('json提取到参数：%s' % extract_date)
                    self.read.write_yaml_data(extract_date)
        except:
            logs.error('接口返回值提取异常，请检查yaml文件extract_list表达式是否正确！')


if __name__ == '__main__':
    case_info = get_testcase_yaml(FILE_PATH['YAML'] + '/LoginAPI/login.yaml')[0]
    # print(case_info)
    req = RequestBase()
    # res = req.specification_yaml(case_info)
    res = req.specification_yaml(case_info)
    print(res)
